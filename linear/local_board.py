import json
from pathlib import PurePosixPath
from uuid import UUID, uuid4, uuid5

from factory_outcome import context_json
from factory_plan import _task_order
from linear_agent_worker import WorkerError


STATES = {'Backlog', 'Todo', 'In Progress', 'In Review', 'Done', 'Canceled', 'Duplicate'}
_PLACEHOLDER = '00000000-0000-0000-0000-000000000001'


def _card(issue, number, title, state, milestone, parent, blockers):
    return dict(id=issue, identifier=f'LOCAL-{number}', title=title, description=title,
                state=state, priority=2, milestone=milestone, parent=parent,
                blockers=blockers, comments=[], assignee=None, delegate=None)


def _planned_card(card, goal, task):
    return card | dict(description=f"Goal: {goal}\n\n{task['description']}", priority=task['priority'])


def validate_plan_context(goal, task, *, number=1, issue=_PLACEHOLDER,
                          milestone=_PLACEHOLDER, parent=_PLACEHOLDER, blockers=None):
    """Check known mandatory context, without predicting future prerequisite results."""
    card = _card(issue, number, task['title'], 'In Progress', milestone, parent,
                 blockers if blockers is not None else [_PLACEHOLDER for _ in task['depends_on']])
    try:
        context_json(_planned_card(card, goal, task), task['paths'], {}, [])
    except ValueError as error:
        raise WorkerError(str(error)) from error


class LocalBoard:
    def __init__(self, store, project):
        self.store, self.project = store, project
        with store.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS local_issue (
                    project TEXT NOT NULL, number INTEGER NOT NULL, issue TEXT NOT NULL,
                    title TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'Todo',
                    paths TEXT NOT NULL DEFAULT '[]', blockers TEXT NOT NULL DEFAULT '[]',
                    PRIMARY KEY (project, number), UNIQUE (project, issue)
                );
                CREATE TABLE IF NOT EXISTS local_comment (
                    seq INTEGER PRIMARY KEY, project TEXT NOT NULL, issue TEXT NOT NULL,
                    key TEXT NOT NULL, body TEXT NOT NULL, UNIQUE (project, key)
                );
                CREATE TABLE IF NOT EXISTS local_assignment (
                    project TEXT NOT NULL, issue TEXT NOT NULL, role TEXT NOT NULL, log TEXT NOT NULL,
                    PRIMARY KEY (project, issue)
                );
                CREATE TABLE IF NOT EXISTS local_plan_task (
                    project TEXT NOT NULL, goal TEXT NOT NULL, task_key TEXT NOT NULL,
                    issue TEXT NOT NULL, task TEXT NOT NULL,
                    PRIMARY KEY (project, goal, task_key), UNIQUE (project, issue)
                );
            ''')
            db.execute('''INSERT INTO local_issue(project, number, issue, title) VALUES (?,0,?,'Local goal')
                          ON CONFLICT(project, number) DO NOTHING''', (project, str(uuid4())))
            self.goal = db.execute('SELECT issue FROM local_issue WHERE project=? AND number=0', (project,)).fetchone()[0]
        self.milestones = [str(uuid5(UUID(self.goal), 'milestone'))]

    def _issue(self, db, issue):
        row = db.execute('SELECT * FROM local_issue WHERE project=? AND issue=?', (self.project, issue)).fetchone()
        if row is None:
            raise WorkerError('Issue is not on this local board.')
        return row

    def read(self):
        with self.store.db() as db:
            db.execute('BEGIN')
            cards = {r['issue']: _card(r['issue'], r['number'], r['title'], r['state'],
                                      self.milestones[0], self.goal if r['number'] else None,
                                      json.loads(r['blockers']))
                     for r in db.execute('SELECT * FROM local_issue WHERE project=? ORDER BY number', (self.project,))}
            for row in db.execute('SELECT issue, body FROM local_comment WHERE project=? ORDER BY seq', (self.project,)):
                cards[row['issue']]['comments'].append(row['body'])
            for row in db.execute('SELECT issue, goal, task FROM local_plan_task WHERE project=?', (self.project,)):
                task = json.loads(row['task'])
                cards[row['issue']] = _planned_card(cards[row['issue']], row['goal'], task)
            return cards

    def add_plan(self, goal: str, tasks: list[dict]) -> dict[str, str]:
        """Atomically admit approved builders; goal/key retries never replace work."""
        if not isinstance(goal, str) or not goal.strip():
            raise WorkerError('Expected a local plan goal.')
        goal = goal.strip()
        try:
            _task_order(tasks, ['00000000-0000-0000-0000-000000000001'])
        except ValueError as error:
            raise WorkerError(str(error)) from error
        if not tasks:
            return {}
        proposals = {task['key']: json.dumps(task, sort_keys=True) for task in tasks}
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = {row['task_key']: row for row in db.execute(
                'SELECT task_key, issue, task FROM local_plan_task WHERE project=? AND goal=?',
                (self.project, goal))}
            for key, proposal in proposals.items():
                if key in existing and existing[key]['task'] != proposal:
                    raise WorkerError(f'Local plan task already has different approved work: {key}')
            ids = {key: existing[key]['issue'] if key in existing else str(uuid4()) for key in proposals}
            number = db.execute('SELECT max(number) FROM local_issue WHERE project=?', (self.project,)).fetchone()[0]
            references = {}
            for task in tasks:
                key = task['key']
                if key in existing:
                    existing_number = self._issue(db, ids[key])['number']
                    validate_plan_context(goal, task, number=existing_number, issue=ids[key],
                                          milestone=self.milestones[0], parent=self.goal,
                                          blockers=[ids[d] for d in task['depends_on']])
                    references[key] = f'LOCAL-{existing_number}'
                    continue
                number += 1
                validate_plan_context(goal, task, number=number, issue=ids[key],
                                      milestone=self.milestones[0], parent=self.goal,
                                      blockers=[ids[d] for d in task['depends_on']])
                db.execute('''INSERT INTO local_issue(project, number, issue, title, paths, blockers)
                              VALUES (?,?,?,?,?,?)''',
                           (self.project, number, ids[key], task['title'], json.dumps(task['paths']),
                            json.dumps([ids[dependency] for dependency in task['depends_on']])))
                db.execute('INSERT INTO local_plan_task(project, goal, task_key, issue, task) VALUES (?,?,?,?,?)',
                           (self.project, goal, key, ids[key], proposals[key]))
                references[key] = f'LOCAL-{number}'
            return references

    def add(self, title, paths, blockers=(), *, role='builder', log=''):
        if not isinstance(title, str) or not title.strip():
            raise WorkerError('Expected a task title.')
        if (role not in ('builder', 'triage') or not isinstance(log, str)
                or (not log.strip() if role == 'triage' else bool(log))):
            raise WorkerError('Expected a private log for triage only.')
        if not isinstance(paths, (tuple, list)) or not paths or any(
                not isinstance(p, str) or not p or '\0' in p or p.startswith('/') or '..' in PurePosixPath(p).parts
                or '.git' in p.lower().split('/')
                or str(PurePosixPath(p)) != p for p in paths):
            raise WorkerError('Expected repository-relative paths.')
        blockers = list(dict.fromkeys(blockers))
        issue = str(uuid4())
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for blocker in blockers:
                if self._issue(db, blocker)['number'] == 0:
                    raise WorkerError('The local goal cannot be a dependency.')
            db.execute('''INSERT INTO local_issue(project, number, issue, title, paths, blockers)
                          SELECT ?, max(number)+1, ?, ?, ?, ? FROM local_issue WHERE project=?''',
                       (self.project, issue, title, json.dumps(paths), json.dumps(blockers), self.project))
            if role != 'builder':
                db.execute('INSERT INTO local_assignment VALUES (?,?,?,?)', (self.project, issue, role, log))
        return issue

    def assignment(self, issue):
        row = self.store.one('''SELECT a.role, a.log FROM local_issue i LEFT JOIN local_assignment a
                                ON a.project=i.project AND a.issue=i.issue
                                WHERE i.project=? AND i.issue=?''', self.project, issue)
        if row is None:
            raise WorkerError('Issue is not on this local board.')
        return ('builder', '') if row['role'] is None else (row['role'], row['log'])

    def scopes(self):
        with self.store.db() as db:
            return {r['issue']: json.loads(r['paths']) for r in db.execute(
                'SELECT issue, paths FROM local_issue WHERE project=? AND number>0', (self.project,))}

    def resolve(self, reference):
        reference = reference.strip()
        row = self.store.one('''SELECT issue FROM local_issue
            WHERE project=? AND (issue=? OR 'LOCAL-' || number=?)''',
            self.project, reference.lower(), reference.upper())
        if row is None:
            raise WorkerError('Issue is not on this local board.')
        return row['issue']

    def comment(self, issue, body, key):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._issue(db, issue)
            row = db.execute('SELECT issue, body FROM local_comment WHERE project=? AND key=?',
                             (self.project, key)).fetchone()
            if row is None:
                db.execute('INSERT INTO local_comment(project, issue, key, body) VALUES (?,?,?,?)',
                           (self.project, issue, key, body))
            elif tuple(row) != (issue, body):
                raise WorkerError('Comment key already has a different target or body.')

    def transition(self, issue, expected, state):
        if state not in STATES:
            raise WorkerError('Unknown local workflow state.')
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = self._issue(db, issue)['state']
            if current == state:
                return
            if current != expected:
                raise WorkerError('Issue state changed since it was read.')
            db.execute('UPDATE local_issue SET state=? WHERE project=? AND issue=?', (state, self.project, issue))

    def block(self, issue, blocker):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            graph = {r['issue']: json.loads(r['blockers']) for r in db.execute(
                'SELECT issue, blockers FROM local_issue WHERE project=? AND number>0', (self.project,))}
            if issue not in graph or blocker not in graph:
                raise WorkerError('Dependencies require two tasks on this local board.')
            if blocker in graph[issue]:
                return
            seen, todo = set(), [blocker]
            while todo:
                node = todo.pop()
                if node == issue:
                    raise WorkerError('Dependency would create a cycle.')
                if node not in seen:
                    seen.add(node)
                    todo.extend(graph[node])
            db.execute('UPDATE local_issue SET blockers=? WHERE project=? AND issue=?',
                       (json.dumps(graph[issue] + [blocker]), self.project, issue))
