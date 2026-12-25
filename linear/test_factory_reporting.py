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
    def test_unknown_original_owner_cannot_be_adopted_on_retry(self):
        with TemporaryDirectory() as root:
            board = DemoBoard()
            issue = board.add('Task')
            path = Path(root) / 'state.db'
            reporter = Reporter(board, Claims(Store(path), 'fixture'), [issue])
            read = board.read

            def unavailable():
                raise TimeoutError('Fixture board timeout.')

            board.read = unavailable
            reporter.notify(issue, 'Old progress', 'progress')
            board.read = read
            board.cards[issue]['assignee'] = str(uuid4())
            restarted = Reporter(board, Claims(Store(path), 'fixture'), [issue])
            with self.assertRaisesRegex(WorkerError, 'no original owner'):
                restarted.flush()
            restarted.notify(issue, 'Old progress', 'progress')
            restarted.notify(issue, 'New progress', 'new-progress')
            self.assertEqual(board.cards[issue]['comments'], ['New progress'])

    def test_notify_never_raises_on_claim_or_progress_delivery_failure(self):
        for kind in ('CLAIM', 'PROGRESS'):
            with self.subTest(kind=kind), TemporaryDirectory() as root:
                board = DemoBoard()
                issue = board.add('Task')
                reporter = Reporter(board, Claims(Store(Path(root) / 'state.db'), 'fixture'), [issue])
                comment = board.comment
                attempts = []

                def unavailable(issue, body, key):
                    attempts.append(key)
                    raise TimeoutError('Fixture delivery timeout.')

                board.comment = unavailable
                reporter.notify(issue, kind, kind.lower())
                self.assertEqual(len(attempts), 1)
                self.assertEqual(board.cards[issue]['comments'], [])
                board.comment = comment
                reporter.flush()
                self.assertEqual(board.cards[issue]['comments'], [kind])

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
