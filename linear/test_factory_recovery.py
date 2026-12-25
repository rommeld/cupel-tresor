import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from uuid import uuid4

from demo import DemoBoard
from factory import Shift
from factory_board import Board
from factory_claims import Claims
import factory_publish
from linear_agent import Store
from linear_agent_worker import WorkerError
from test_factory_board import BLOCKER, PARENT, GraphFixture


class RecoveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.board = DemoBoard()
        self.goal, self.issue = map(self.board.add, ('Goal', 'Task'))
        self.started, self.ended = asyncio.Event(), asyncio.Event()
        self.calls = []

    def shift(self):
        claims = Claims(Store(self.root / 'db'), 'recovery')
        runner = SimpleNamespace(repos={'demo/code': {}}, revision=lambda _: 'fixture', run=self.worker)
        return Shift(self.board, claims, runner, self.root, dict(goal=self.goal, repository='demo/code',
                     workers=1, turn_limit=3, auto_backlog=True, tasks={self.issue: ['src']}))

    async def worker(self, event, *args):
        self.calls.append(event['key'])
        self.started.set()
        try:
            await asyncio.Future()
        finally:
            self.ended.set()

    async def test_prelaunch_transition_failure_releases_unaccepted_reservation(self):
        def reject(issue, expected, state):
            raise WorkerError('Fixture transition rejected before commit')

        self.board.transition = reject
        shift = self.shift()
        with self.assertRaises((WorkerError, ExceptionGroup)):
            await asyncio.wait_for(shift.run(), 5)
        self.assertEqual(self.board.cards[self.issue]['state'], 'Todo')
        self.assertEqual(shift.claims.active(), [])
        self.assertEqual(shift.claims.spent(), 0)
        self.assertFalse(self.calls)

    async def test_uncertain_acceptance_preserves_claim_for_reconciliation(self):
        transition = self.board.transition

        def lose_reply(issue, expected, state):
            transition(issue, expected, state)
            raise WorkerError('Fixture lost transition reply')

        self.board.transition = lose_reply
        shift = self.shift()
        with self.assertRaises((WorkerError, ExceptionGroup)):
            await asyncio.wait_for(shift.run(), 5)
        self.board.transition = transition
        row, = shift.claims.active()
        self.assertFalse(shift.claims.valid(self.issue, row['run']))
        self.assertEqual(self.board.cards[self.issue]['state'], 'In Progress')
        shift.reconcile(row['run'])
        await asyncio.wait_for(shift.run(), 5)
        self.assertEqual(self.board.cards[self.issue]['state'], 'Backlog')
        self.assertEqual(shift.claims.spent(), 0)
        self.assertFalse(self.calls)

    async def test_watch_shutdown_leaves_reconcilable_run_and_no_automatic_retry(self):
        stop, shift = asyncio.Event(), self.shift()
        task = asyncio.create_task(shift.watch(stop))
        try:
            await asyncio.wait_for(self.started.wait(), 5)
            stop.set()
            await asyncio.wait_for(asyncio.shield(task), 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(self.ended.is_set())
        restarted = self.shift()
        row, = restarted.claims.active()
        self.assertEqual(row['run'], self.calls[0])
        self.assertFalse(restarted.claims.valid(self.issue, row['run']))
        self.assertIn('reconcile', restarted.preview())
        await asyncio.wait_for(restarted.run(), 5)
        restarted.reconcile(row['run'])
        self.assertEqual(restarted.latest(self.issue)['outcome'], 'failed')
        await asyncio.wait_for(restarted.run(), 5)
        self.assertEqual(self.board.cards[self.issue]['state'], 'Backlog')
        self.assertEqual(self.calls, [row['run']])
        self.assertEqual(restarted.claims.spent(), 1)
        self.assertEqual(restarted.claims.active(), [])

    async def test_closed_goal_wins_over_completed_worker(self):
        async def close_goal(*args):
            self.board.cards[self.goal]['state'] = 'Done'
            return json.dumps(dict(version=1, outcome='completed', evidence='checked README')), None

        shift = self.shift()
        shift.runner.run = close_goal
        self.assertIn('closed', await asyncio.wait_for(shift.run(), 5))
        self.assertEqual(self.board.cards[self.issue]['state'], 'In Progress')
        row, = shift.claims.active()
        self.assertFalse(shift.claims.valid(self.issue, row['run']))
        self.assertNotIn('HANDOFF', str(self.board.messages))

    async def test_startup_recovers_one_publication_notice_without_dispatch(self):
        class TimestampedGraph(GraphFixture):
            def graph(self, query, variables, token):
                result = super().graph(query, variables, token)
                if query.startswith('mutation BoardComment'):
                    for comment in self.comments.get(variables['input']['issueId'], []):
                        comment.setdefault('createdAt', '2026-01-01T00:00:00Z')
                return result

        api = TimestampedGraph()
        board = Board(api)
        store = Store(self.root / 'db')
        claims = Claims(store, board.project)
        factory_publish.schema(store)
        store.save('''INSERT INTO factory_promotion(project, issue, run, artifact_id, upstream, fork, branch, revision, ref)
                      VALUES (?, ?, ?, 'artifact', 'fixture/code', 'fixture/fork', 'main', 'base', 'fixture-ref')''',
                   board.project, BLOCKER, str(uuid4()))
        for _ in range(2):
            shift = Shift(board, claims, None, self.root,
                          dict(goal=PARENT, repository='fixture/code', tasks={BLOCKER: ['src']}, turn_limit=1))
            await asyncio.wait_for(shift.run(), 5)
        self.assertEqual([msg['body'] for msg in api.comments.get(BLOCKER, [])], [factory_publish.INSPECTION])
        self.assertEqual(factory_publish.uncertain(store, board.project), {BLOCKER})
        self.assertEqual(claims.spent(), 0)
