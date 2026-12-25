from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from factory import Shift
from factory_claims import Claims
from linear_agent import Store
from linear_agent_worker import WorkerError
from local_board import LocalBoard


class LocalBoardTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(self.root / 'state.db')
        self.board = LocalBoard(self.store, 'demo')

    def test_restart_preserves_board_and_shift_queue(self):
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
        shift = Shift(board, Claims(board.store, board.project), None, self.root,
                      dict(goal=board.goal, repository='demo/repo', tasks=board.scopes(), turn_limit=1))
        self.assertEqual(shift.queue(cards)[0], [second])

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
