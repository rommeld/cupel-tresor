import json
from pathlib import Path
from sqlite3 import IntegrityError
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from uuid import uuid4

from demo import DemoBoard
from factory import Shift
from factory_claims import Claims
from factory_final import Finals
from linear_agent import Store
from linear_agent_worker import WorkerError


class LossyBoard(DemoBoard):
    def __init__(self):
        super().__init__()
        self.fail = None

    def _after(self, operation, issue):
        if self.fail == (operation, issue):
            self.fail = None
            raise WorkerError('Lost response after commit.')

    def comment(self, issue, body, key):
        super().comment(issue, body, key)
        self._after('comment', issue)

    def block(self, issue, blocker):
        super().block(issue, blocker)
        self._after('block', issue)

    def transition(self, issue, expected, state):
        super().transition(issue, expected, state)
        self._after('transition', issue)


class FinalsTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'state.db'
        self.board = LossyBoard()
        self.board.project = str(uuid4())
        self.a, self.b, self.peer = map(self.board.add, ('A', 'B', 'Peer'))
        self.reopen()

    def reopen(self):
        self.claims = Claims(Store(self.path), self.board.project)
        self.finals = Finals(self.board, self.claims, [self.a, self.b, self.peer])

    def start(self, issue):
        card = self.board.read()[issue]
        run = self.claims.acquire(issue, 'worker', 600)
        self.board.transition(issue, 'Todo', 'In Progress')
        return card, run

    def test_finish_rolls_back_outcome_when_intent_cannot_be_saved(self):
        root = self.path.parent
        goal = self.board.add('Goal')
        shift = Shift(self.board, self.claims, None, root,
                      dict(goal=goal, repository='demo/repo', tasks={self.a: ['.']}))
        shift.closing = False
        self.claims.store.save('''CREATE TRIGGER reject_intent BEFORE INSERT ON factory_final
                                   BEGIN SELECT RAISE(ABORT, 'fixture'); END''')
        with shift.leadership():
            card, run = self.start(self.a)
            with self.assertRaises(IntegrityError):
                shift.finish(card, run, 'a' * 40, dict(outcome='completed', evidence='Local evidence'), None)
            self.assertIsNone(self.claims.store.one('SELECT 1 FROM factory_result WHERE run=?', run))
            self.assertEqual(shift.finals.pending(), set())
            self.assertFalse(self.board.messages)
            self.claims.store.save('DROP TRIGGER reject_intent')
            self.board.fail = ('transition', self.a)
            shift.finish(card, run, 'a' * 40, dict(outcome='completed', evidence='Local evidence'), None)
            self.assertEqual(shift.latest(self.a)['outcome'], 'completed')
            self.assertEqual(shift.finals.pending(), {self.a})
        self.reopen()
        self.finals.flush()
        self.assertEqual(self.finals.pending(), set())
        self.assertEqual(self.claims.active(), [])
        self.assertEqual(self.board.cards[self.a]['comments'], [
            f'HANDOFF: completed; worker; run {run}; revision {"a" * 40}; checks not confirmed. Details saved locally.'])

    def test_partial_delivery_retries_after_restart_without_stalling_siblings(self):
        card, run = self.start(self.a)
        self.finals.stage(card, run, 'Backlog', 'Untrusted fixture output', peer=self.peer)
        self.finals.stage(*self.start(self.b), 'In Review', 'Untrusted fixture output')
        self.assertEqual(self.finals.pending(), {self.a, self.b})
        self.assertFalse(self.board.messages)

        failures = [('block', self.a), ('comment', self.peer), ('comment', self.a), ('transition', self.a)]
        for operation, issue in failures:
            with self.subTest(operation=operation, issue=issue):
                self.board.fail = operation, issue
                self.finals.flush()
                self.assertIsNone(self.board.fail)
                self.assertEqual(self.finals.pending(), {self.a})
                self.assertEqual(self.finals.conflicts(), set())
                self.assertEqual(self.board.cards[self.b]['state'], 'In Review')
                self.assertEqual([row['run'] for row in self.claims.active()], [run])
                self.reopen()

        self.claims.store.save('UPDATE factory_claim SET expires=0 WHERE run=?', run)
        self.finals.flush()
        self.finals.flush()
        self.assertEqual(self.finals.pending(), set())
        self.assertEqual(self.claims.active(), [])
        self.assertEqual(self.board.cards[self.a]['state'], 'Backlog')
        self.assertEqual(self.board.cards[self.a]['blockers'], [self.peer])
        self.assertEqual(len(self.board.messages), 3)
        self.assertNotIn('Untrusted fixture output', str(self.board.messages))

    def test_changed_cards_conflict_without_delivery(self):
        for field, value in [('assignee', str(uuid4())), ('delegate', str(uuid4())),
                             ('description', 'New acceptance criteria'), ('state', 'Canceled'),
                             ('state', 'In Review')]:
            with self.subTest(field=field, value=value):
                issue = self.a
                card, run = self.start(issue)
                self.finals.stage(card, run, 'In Review', '')
                self.board.cards[issue][field] = value
                self.finals.flush()
                self.reopen()
                self.assertEqual(self.finals.conflicts(), {issue})
                self.assertEqual(self.finals.pending(), set())
                self.assertEqual(self.board.cards[issue][field], value)
                self.assertTrue(self.claims.valid(issue, run))
                self.assertTrue(self.claims.release(issue, run))
                self.board.cards[issue] = card
        self.assertFalse(self.board.messages)

    def test_conflicted_result_cannot_be_promoted_or_reused_after_reconciliation(self):
        root = self.path.parent
        goal = self.board.add('Goal')
        self.board.cards[self.b]['blockers'] = [self.a]
        runner = SimpleNamespace(repos={'demo/repo': {'fork': 'demo-fork/repo'}}, publisher=object())
        result = dict(version=1, outcome='completed', evidence='Fixture evidence')

        def shift():
            return Shift(self.board, self.claims, runner, root, dict(
                goal=goal, repository='demo/repo', mode='patch', tasks={self.a: ['.'], self.b: ['.']}))

        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                self.board.cards[self.a]['state'] = 'Todo'
                current = shift()
                current.closing = False
                with current.leadership():
                    card, run = self.start(self.a)
                    current.prompt(card, self.board.read())
                    self.board.transition(self.a, 'In Progress', 'In Review')
                    if legacy:
                        current.finals.stage(card, run, 'In Review', 'completed',
                                             record=(goal, 'demo/repo', 'a' * 40, 'fixture-artifact'))
                        (root / f'{run}.txt').write_text(json.dumps(result))
                        self.claims.store.save("UPDATE factory_final SET status='conflict' WHERE run=?", run)
                    else:
                        current.finish(card, run, 'a' * 40, result, 'fixture-artifact')
                    self.assertEqual(current.finals.conflicts(), {self.a})
                self.claims.store.save('UPDATE factory_claim SET expires=0 WHERE run=?', run)
                self.reopen()
                shift().reconcile(run)
                self.reopen()
                current = shift()
                self.assertEqual(current.finals.conflicts(), set())
                self.assertEqual(self.board.cards[self.a]['state'], 'In Review')
                with self.assertRaisesRegex(WorkerError, 'No verified patch'):
                    current.promote(run, runner, lambda: False, lambda issue: issue == self.a)
                self.board.transition(self.a, 'In Review', 'Done')
                cards = self.board.read()
                with self.assertRaisesRegex(WorkerError, 'Missing or stale factory handoff'):
                    current.prompt(cards[self.b], cards)
                self.assertIsNone(current.latest(self.a)['artifact'])

    def test_project_mismatch_blocks_delivery(self):
        self.finals.stage(*self.start(self.a), 'In Review', '')
        self.board.project = str(uuid4())
        self.finals.flush()
        self.assertEqual(self.finals.conflicts(), {self.a})
        self.assertEqual(self.board.cards[self.a]['state'], 'In Progress')
        self.assertFalse(self.board.messages)

    def test_replaced_claim_cannot_deliver_or_release_new_run(self):
        card, run = self.start(self.a)
        self.finals.stage(card, run, 'In Review', '')
        self.assertTrue(self.claims.release(self.a, run))
        replacement = self.claims.acquire(self.a, 'worker', 600)
        self.finals.flush()
        self.assertEqual(self.finals.conflicts(), {self.a})
        self.assertEqual(self.finals.pending(), set())
        self.assertTrue(self.claims.valid(self.a, replacement))
        self.assertEqual(self.board.cards[self.a]['state'], 'In Progress')
        self.assertFalse(self.board.messages)
