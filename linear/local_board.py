import json
from pathlib import PurePosixPath
from uuid import UUID, uuid4, uuid5

from linear_agent_worker import WorkerError


STATES = {'Backlog', 'Todo', 'In Progress', 'In Review', 'Done', 'Canceled', 'Duplicate'}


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
            cards = {r['issue']: dict(id=r['issue'], identifier=f"LOCAL-{r['number']}", title=r['title'],
                                     description=r['title'], state=r['state'], priority=2,
                                     milestone=self.milestones[0], parent=self.goal if r['number'] else None,
                                     blockers=json.loads(r['blockers']), comments=[], assignee=None, delegate=None)
                     for r in db.execute('SELECT * FROM local_issue WHERE project=? ORDER BY number', (self.project,))}
            for row in db.execute('SELECT issue, body FROM local_comment WHERE project=? ORDER BY seq', (self.project,)):
                cards[row['issue']]['comments'].append(row['body'])
            return cards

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
