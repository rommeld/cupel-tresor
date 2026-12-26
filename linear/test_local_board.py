from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
import unittest

from factory import Shift
from factory_claims import Claims
from factory_plan import parse_plan
from linear_agent import Store
from linear_agent_worker import WorkerError
from local import LocalShift
from local_board import LocalBoard


def plan_tasks():
    tasks = [dict(key=key, title=f'Build {key}', description=f'Implement {key}.\nAcceptance test: Check {key}.',
                  priority=priority, milestone='00000000-0000-0000-0000-000000000001',
                  paths=[f'src/{key}.py'], depends_on=dependencies)
             for key, priority, dependencies in [('second', 3, ['first']), ('first', 1, [])]]
    return parse_plan(json.dumps(dict(repo='local/repo', tasks=tasks)), 'local/repo',
                      ['00000000-0000-0000-0000-000000000001'])


class LocalBoardTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(self.root / 'state.db')
        self.board = LocalBoard(self.store, 'demo')

    async def test_restart_preserves_board_and_shift_queue(self):
        first = self.board.add('Check overview', ['overview'])
        second = self.board.add('Check details', ['docs/details'], [first])
        self.board.transition(first, 'Todo', 'Done')
        self.board.comment(first, 'Checked', 'result')
        board = LocalBoard(Store(self.store.path), 'demo')
        board.comment(first, 'Checked', 'result')
        board.transition(first, 'Todo', 'Done')
        self.assertEqual(board.project, 'demo')
        self.assertEqual(board.goal, self.board.goal)
        self.assertEqual(board.milestones, self.board.milestones)
        cards = board.read()
        self.assertIsNone(cards[board.goal]['parent'])
        self.assertEqual(cards[first]['comments'], ['Checked'])
        self.assertEqual(cards[second]['parent'], board.goal)
        self.assertEqual(cards[second]['description'], 'Check details')
        self.assertEqual(board.scopes(), {first: ['overview'], second: ['docs/details']})
        self.assertEqual(board.resolve(cards[second]['identifier'].lower()), second)
        self.assertEqual(board.resolve(first), first)

        calls = []
        outcome = dict(version=1, outcome='completed', evidence='Fixture overview check passed.')

        async def run(event, *_):
            calls.append(event['issue'])
            return json.dumps(outcome), None

        runner = SimpleNamespace(repos={'demo/repo': {}}, revision=lambda _: 'a' * 40, run=run)

        def shift_for(board):
            return Shift(board, Claims(board.store, board.project), runner, self.root,
                         dict(goal=board.goal, repository='demo/repo', tasks=board.scopes(), turn_limit=2))

        shift = shift_for(board)
        ready, summary = shift.queue(cards)
        self.assertEqual(ready, [])
        self.assertIn('prerequisite evidence unavailable', summary)
        self.assertIsNone(shift.latest(first))

        board.transition(first, 'Done', 'Todo')
        await shift.run()
        self.assertEqual(calls, [first])
        cards = board.read()
        self.assertEqual(cards[first]['state'], 'In Review')
        self.assertEqual(cards[second]['state'], 'Todo')
        self.assertEqual(shift.queue(cards)[0], [])
        board.transition(first, 'In Review', 'Done')

        restarted = LocalBoard(Store(self.store.path), 'demo')
        shift = shift_for(restarted)
        result = shift.latest(first)
        self.assertEqual(result['outcome'], 'completed')
        self.assertEqual(json.loads((self.root / f"{result['run']}.txt").read_text()), outcome)
        self.assertEqual(shift.queue(restarted.read())[0], [second])

    def test_concurrent_open_add_and_comment(self):
        start = Barrier(8, timeout=5)

        def write(n):
            start.wait()
            board = LocalBoard(self.store, 'parallel')
            board.comment(board.goal, 'Opened', 'open')
            return board.goal, board.add(f'Task {n}', ['.'])

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(write, range(8)))
        board = LocalBoard(self.store, 'parallel')
        cards = board.read()
        self.assertEqual({goal for goal, _ in results}, {board.goal})
        self.assertEqual(len({issue for _, issue in results}), 8)
        self.assertEqual(len({card['identifier'] for card in cards.values()}), 9)
        self.assertEqual(cards[board.goal]['comments'], ['Opened'])

    def test_admission_rejects_git_metadata_segments(self):
        for path in ('.git/config', 'nested/.GiT/config', '.GIT'):
            with self.subTest(path=path), self.assertRaises(WorkerError):
                self.board.add('Task', ['src', path])
        self.assertEqual(self.board.scopes(), {})
        issue = self.board.add('Task', ['docs/.github'])
        self.assertEqual(self.board.scopes(), {issue: ['docs/.github']})

    def test_plan_persists_scopes_dependencies_and_worker_context(self):
        manual = self.board.add('Existing task', ['docs'])
        tasks = plan_tasks()
        refs = self.board.add_plan('Make the fixture useful', tasks)
        self.assertEqual(set(refs), {'first', 'second'})
        board = LocalBoard(Store(self.store.path), 'demo')
        first, second = (board.resolve(refs[key]) for key in ('first', 'second'))
        cards = board.read()
        self.assertEqual(cards[second]['blockers'], [first])
        self.assertEqual(cards[first]['blockers'], [])
        self.assertEqual(cards[first]['priority'], 1)
        self.assertEqual(cards[second]['priority'], 3)
        self.assertEqual(cards[manual]['description'], 'Existing task')
        self.assertEqual(cards[manual]['priority'], 2)
        self.assertEqual(board.scopes(), {manual: ['docs'], first: ['src/first.py'], second: ['src/second.py']})
        for issue in (first, second):
            self.assertEqual(board.assignment(issue), ('builder', ''))
            self.assertEqual(cards[issue]['state'], 'Todo')
            self.assertEqual(cards[issue]['parent'], board.goal)
            self.assertEqual(cards[issue]['milestone'], board.milestones[0])
        runner = SimpleNamespace(repos={'local/repo': {}}, revision=lambda _: 'a' * 40)
        shift = LocalShift(board, Claims(board.store, board.project), runner, self.root,
                           dict(goal=board.goal, repository='local/repo', tasks=board.scopes(), turn_limit=2))
        prompt = shift.prompt(cards[first], cards)
        self.assertIn('Make the fixture useful', prompt)
        self.assertIn('Implement first.', prompt)
        self.assertIn('Acceptance test: Check first.', prompt)
        self.assertIn('src/first.py', prompt)
        self.assertEqual(tasks, plan_tasks())

    def test_plan_retry_race_preserves_existing_work(self):
        start = Barrier(8, timeout=5)

        def admit(_):
            board = LocalBoard(self.store, 'demo')
            start.wait()
            return board.add_plan('Shared goal', plan_tasks())

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(admit, range(8)))
        self.assertTrue(all(result == results[0] for result in results))
        refs = results[0]
        first = self.board.resolve(refs['first'])
        self.board.transition(first, 'Todo', 'In Progress')
        self.board.comment(first, 'Work started', 'started')
        self.assertEqual(self.board.add_plan('Shared goal', list(reversed(plan_tasks()))), refs)
        changed = plan_tasks()
        changed[0]['title'] = 'Different work'
        changed.append(dict(changed[0], key='third', depends_on=[]))
        with self.assertRaises(WorkerError):
            self.board.add_plan('Shared goal', changed)
        cards = self.board.read()
        self.assertEqual(len(cards), 3)
        self.assertEqual(cards[first]['state'], 'In Progress')
        self.assertEqual(cards[first]['comments'], ['Work started'])
        self.assertEqual(cards[self.board.resolve(refs['second'])]['title'], 'Build second')
        other = LocalBoard(self.store, 'other')
        other.add_plan('Shared goal', plan_tasks())
        self.assertEqual(len(other.scopes()), 2)

    def test_plan_boundary_revalidates_schema_and_graph(self):
        variants = [dict(paths=['../escape']), dict(paths=['src/*.py']), dict(paths=['nested/.GiT/config']),
                    dict(depends_on=['missing']), dict(depends_on=['second']), dict(priority=True),
                    dict(description='No acceptance'), dict(milestone=self.board.milestones[0]), dict(extra=True)]
        for change in variants:
            tasks = deepcopy(plan_tasks())
            tasks[1].update(change)
            with self.subTest(change=change), self.assertRaises(WorkerError):
                self.board.add_plan('Goal', tasks)
        for goal in ('', '  ', None):
            with self.subTest(goal=goal), self.assertRaises(WorkerError):
                self.board.add_plan(goal, plan_tasks())
        self.assertEqual(self.board.add_plan('Nothing new', []), {})
        self.assertEqual(self.board.scopes(), {})

    def test_plan_database_failure_rolls_back_whole_admission(self):
        manual = self.board.add('Existing task', ['docs'])
        with self.store.db() as db:
            db.execute("""CREATE TRIGGER reject_second BEFORE INSERT ON local_issue
                          WHEN NEW.title='Build second'
                          BEGIN SELECT RAISE(ABORT, 'fixture failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.board.add_plan('Atomic goal', list(reversed(plan_tasks())))
        self.assertEqual(self.board.scopes(), {manual: ['docs']})
        self.assertEqual(len(self.board.read()), 2)
        with self.store.db() as db:
            db.execute('DROP TRIGGER reject_second')
        refs = self.board.add_plan('Atomic goal', plan_tasks())
        self.assertEqual(set(refs.values()), {'LOCAL-2', 'LOCAL-3'})
        self.assertEqual(len(self.board.read()), 4)

    def test_plan_rejects_oversized_mandatory_context_atomically(self):
        manual = self.board.add('Existing task', ['docs'])
        tasks = plan_tasks()
        # The valid task is visited first, so rejection must roll back any writes.
        tasks[1]['description'] = 'x' * 25000 + '\nAcceptance test: passes.'
        with self.assertRaisesRegex(WorkerError, 'Mandatory worker context'):
            self.board.add_plan('Goal', tasks)
        self.assertEqual(self.board.scopes(), {manual: ['docs']})
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM local_plan_task').fetchone()[0], 0)
        # Do not impose a new global description cap: valid large contexts still fit.
        tasks[1]['description'] = 'x' * 22000 + '\nAcceptance test: passes.'
        self.assertEqual(set(self.board.add_plan('Goal', tasks)), {'first', 'second'})

    def test_plan_is_not_partially_visible_to_watchers(self):
        observations = []

        def observe():
            observations.append((self.board.read(), self.board.scopes()))
            return 0

        class ObservedStore(Store):
            @contextmanager
            def db(self):
                with super().db() as db:
                    db.create_function('observe_plan', 0, observe)
                    yield db

        writer = LocalBoard(ObservedStore(self.store.path), 'demo')
        with writer.store.db() as db:
            db.execute('''CREATE TRIGGER observe_insert AFTER INSERT ON local_issue
                          WHEN NEW.number>0 BEGIN SELECT observe_plan(); END''')
        before = self.board.read()
        writer.add_plan('Visible together', plan_tasks())
        self.assertEqual(observations, [(before, {}), (before, {})])
        self.assertEqual(len(self.board.scopes()), 2)
        for issue in self.board.scopes():
            self.assertIn('Visible together', self.board.read()[issue]['description'])

    def test_isolation_and_dependency_guards(self):
        other = LocalBoard(self.store, 'other')
        foreign = other.add('Another project', ['.'])
        first = self.board.add('First', ['.'])
        second = self.board.add('Second', ['.'], [first])
        for operation in (lambda: self.board.resolve(foreign), lambda: self.board.add('Cross-board', ['.'], [foreign]),
                          lambda: self.board.add('Escape', ['../escape']),
                          lambda: self.board.block(first, foreign), lambda: self.board.block(first, second),
                          lambda: self.board.block(first, first), lambda: self.board.transition(foreign, 'Todo', 'Done'),
                          lambda: self.board.comment(foreign, 'Not here', 'result')):
            with self.assertRaises(WorkerError):
                operation()
        self.board.block(second, first)
        self.board.comment(first, 'First board', 'result')
        other.comment(foreign, 'Other board', 'result')
        self.assertEqual(set(self.board.read()), {self.board.goal, first, second})
        self.assertEqual(set(other.read()), {other.goal, foreign})
        self.assertEqual(self.board.read()[second]['blockers'], [first])
        self.assertEqual(other.read()[foreign]['comments'], ['Other board'])
