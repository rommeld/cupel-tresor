from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from demo import DemoBoard
from factory import Reporter
from factory_claims import Claims
from linear_agent import Store
from linear_agent_worker import WorkerError


class ReportingTest(unittest.TestCase):
    def test_failed_issue_does_not_block_siblings_and_replays_after_restart(self):
        class Board(DemoBoard):
            offline = True

            def comment(self, issue, body, key):
                super().comment(issue, body, key)
                if self.offline and issue == first:
                    raise WorkerError('Lost response.')

        board = Board()
        first, sibling = board.add('First'), board.add('Sibling')
        with TemporaryDirectory() as root:
            path = Path(root) / 'state.db'

            def reopen(allowed):
                return Reporter(board, Claims(Store(path), 'fixture'), allowed)

            reporter = reopen([first, sibling])
            with self.assertRaises(WorkerError):
                reporter.post(first, 'Started', 'start')
            reporter.notify(first, 'Progress', 'progress')
            reporter.post(sibling, 'Sibling started', 'start')
            self.assertEqual(board.cards[sibling]['comments'], ['Sibling started'])
            self.assertEqual(board.cards[first]['comments'], ['Started'])
            reporter = reopen([sibling])
            reporter.notify(sibling, 'Sibling progress', 'progress')
            self.assertEqual(board.cards[sibling]['comments'], ['Sibling started', 'Sibling progress'])
            self.assertEqual(board.cards[first]['comments'], ['Started'])
            board.offline = False
            reporter = reopen([first, sibling])
            board.cards[first]['assignee'] = str(uuid4())
            attempts = len(board.messages)
            with self.assertRaisesRegex(WorkerError, 'reassigned'):
                reporter.flush()
            self.assertEqual(len(board.messages), attempts)
            self.assertEqual(board.cards[first]['comments'], ['Started'])
            board.cards[first]['assignee'] = None
            reopen([first, sibling]).flush()
            self.assertEqual(board.cards[first]['comments'], ['Started', 'Progress'])
            self.assertIsNone(reporter.store.one('SELECT 1 FROM factory_report'))
