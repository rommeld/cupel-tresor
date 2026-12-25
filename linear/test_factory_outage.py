import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from demo import DemoBoard
from factory import Shift
from factory_claims import Claims
from linear_agent import Store
from linear_agent_worker import WorkerError


class OutageTest(unittest.IsolatedAsyncioTestCase):
    async def test_completed_work_survives_board_read_outage_and_restart(self):
        class Board(DemoBoard):
            offline = False

            def read(self):
                if self.offline:
                    raise WorkerError('Fixture board unavailable.')
                return super().read()

        root = Path(self.enterContext(TemporaryDirectory()))
        board = Board()
        goal, issue = board.add('Goal'), board.add('Task')
        outcome = dict(version=1, outcome='completed', evidence='Fixture check passed.')
        calls = []

        async def worker(event, *_):
            calls.append(event['session'])
            board.offline = True
            return json.dumps(outcome), None

        runner = SimpleNamespace(repos={'demo/repo': {}}, revision=lambda _: 'a' * 40, run=worker)

        def reopen():
            claims = Claims(Store(root / 'state.db'), 'fixture')
            return Shift(board, claims, runner, root,
                         dict(goal=goal, repository='demo/repo', tasks={issue: ['.']}, turn_limit=2))

        stop = asyncio.Event()

        async def after_scan(_):
            stop.set()

        await asyncio.wait_for(reopen().watch(stop, sleep=after_scan), 5)
        self.assertEqual(len(calls), 1)
        self.assertEqual(board.cards[issue]['state'], 'In Progress')

        board.offline = False
        restarted = reopen()
        pending = restarted.finals.pending()
        await asyncio.to_thread(restarted.finals.flush)
        await asyncio.wait_for(restarted.run(), 5)

        self.assertEqual(pending, {issue}, 'Completed result was not staged during the outage')
        run, = calls
        self.assertEqual(json.loads((root / f'{run}.txt').read_text()), outcome)
        self.assertEqual(restarted.latest(issue)['outcome'], 'completed')
        self.assertEqual(board.cards[issue]['state'], 'In Review')
        self.assertEqual(sum(body.startswith('HANDOFF') for body in board.cards[issue]['comments']), 1)
        self.assertEqual(restarted.finals.pending(), set())
        self.assertEqual(restarted.claims.active(), [])
        self.assertEqual(restarted.claims.spent(), 1)
