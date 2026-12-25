import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from demo import DemoBoard
from factory import Shift
from factory_claims import Claims
from linear_agent import Store
from linear_agent_worker import WorkerError


class DispatchTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.board = DemoBoard()
        self.goal = self.board.add('Goal')
        self.paths, self.started, self.release, self.cancelled = {}, {}, {}, {}
        self.calls = []
        self.running = self.peak = 0
        self.a = self.add('A', 'src', priority=1)
        self.b = self.add('B', 'docs', priority=2)

    def add(self, name, path, *, priority=3, blockers=()):
        issue = self.board.add(name, blockers)
        self.board.cards[issue]['priority'] = priority
        self.paths[issue] = [path]
        self.started[issue], self.release[issue] = asyncio.Event(), asyncio.Event()
        return issue

    def shift(self):
        claims = Claims(Store(self.root / 'db'), 'dispatch')
        runner = SimpleNamespace(repos={'demo/code': {}}, revision=lambda _: 'fixture', run=self.worker)
        return Shift(self.board, claims, runner, self.root, dict(goal=self.goal, repository='demo/code',
                     workers=2, turn_limit=len(self.paths), tasks=self.paths))

    async def worker(self, event, repo, revision, session, remember, cancelled):
        issue = event['issue']
        self.calls.append(issue)
        self.running += 1
        self.peak = max(self.peak, self.running)
        self.started[issue].set()
        try:
            await self.release[issue].wait()
            self.cancelled[issue] = cancelled()
            return json.dumps(dict(version=1, outcome="completed", evidence="checked README")), None
        finally:
            self.running -= 1

    @asynccontextmanager
    async def running_shift(self, shift):
        task = asyncio.create_task(shift.run())
        try:
            await asyncio.wait_for(self.started[self.a].wait(), 5)
            await asyncio.wait_for(self.started[self.b].wait(), 5)
            yield task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def states(self, *issues):
        return [self.board.cards[issue]['state'] for issue in issues]

    def handoffs(self, issue):
        return [body for body in self.board.cards[issue]['comments'] if 'HANDOFF' in body]

    async def test_refills_slot_without_bypassing_dependencies_or_review(self):
        c = self.add('C', 'bundle', blockers=(self.a, self.b))
        d = self.add('D', 'checks')
        overlap = self.add('Overlap', 'docs/README.md')
        shift = self.shift()
        async with self.running_shift(shift) as task:
            self.assertEqual(self.states(self.a, self.b, c, d, overlap),
                             ['In Progress', 'In Progress', 'Todo', 'Todo', 'Todo'])
            self.release[self.b].set()
            try:
                await asyncio.wait_for(self.started[d].wait(), 2)
            except TimeoutError:
                self.fail('D did not start while A was held after B finished')
            self.assertEqual(self.states(self.a, self.b, c, d, overlap),
                             ['In Progress', 'In Review', 'Todo', 'In Progress', 'Todo'])
            self.release[d].set()
            self.release[self.a].set()
            await asyncio.wait_for(task, 5)

        self.board.transition(self.a, 'In Review', 'Done')
        for issue in (c, overlap):
            self.release[issue].set()
        await asyncio.wait_for(self.shift().run(), 5)
        self.assertEqual(self.states(c, overlap), ['Todo', 'Todo'])
        self.assertCountEqual(self.calls, [self.a, self.b, d])

        self.board.transition(self.b, 'In Review', 'Done')
        await asyncio.wait_for(self.shift().run(), 5)
        self.assertEqual(self.states(c, overlap), ['In Review', 'In Review'])
        self.assertCountEqual(self.calls, [self.a, self.b, c, d, overlap])
        self.assertLessEqual(self.peak, 2)

    async def test_handoff_failure_isolated_and_recovered_without_rerun(self):
        loop = asyncio.get_running_loop()
        failed = asyncio.Event()
        comment = self.board.comment

        def fail_a(issue, body, key):
            if issue == self.a and 'HANDOFF' in body:
                loop.call_soon_threadsafe(failed.set)
                raise WorkerError('Fixture handoff failure')
            comment(issue, body, key)

        self.board.comment = fail_a
        shift = self.shift()
        async with self.running_shift(shift) as task:
            self.release[self.a].set()
            await asyncio.wait_for(failed.wait(), 5)
            self.assertEqual(self.states(self.b), ['In Progress'])
            self.release[self.b].set()
            await asyncio.wait_for(task, 5)

        self.assertFalse(self.cancelled[self.b])
        self.assertEqual(self.states(self.a, self.b), ['In Progress', 'In Review'])
        self.assertEqual([len(self.handoffs(i)) for i in (self.a, self.b)], [0, 1])
        self.board.comment = comment
        restarted = self.shift()
        restarted.finals.flush()
        restarted.finals.flush()
        self.assertEqual(self.states(self.a, self.b), ['In Review', 'In Review'])
        self.assertEqual([len(self.handoffs(i)) for i in (self.a, self.b)], [1, 1])
        self.assertCountEqual(self.calls, [self.a, self.b])
        self.assertEqual(restarted.claims.spent(), 2)
        self.assertEqual(restarted.claims.active(), [])

    async def test_pause_stops_active_work_without_refilling(self):
        d = self.add('D', 'checks')
        shift = self.shift()
        async with self.running_shift(shift) as task:
            shift.pause.touch()
            self.release[d].set()
            self.release[self.a].set()
            self.release[self.b].set()
            await asyncio.wait_for(task, 5)
        self.assertEqual(self.cancelled, {self.a: True, self.b: True})
        self.assertEqual(self.states(self.a, self.b, d), ['Backlog', 'Backlog', 'Todo'])
        self.assertCountEqual(self.calls, [self.a, self.b])
        self.assertEqual(shift.claims.active(), [])

    async def test_reservation_rechecks_overlap_with_new_review(self):
        review = self.add('Review', 'src/nested', priority=4)
        self.board.cards[review]['state'] = 'Backlog'
        shift = self.shift()
        read = self.board.read

        def board_read():
            if any(row['issue'] == self.a for row in shift.claims.active()):
                self.board.cards[review]['state'] = 'In Review'
            return read()

        self.board.read = board_read
        for gate in self.release.values():
            gate.set()
        await asyncio.wait_for(shift.run(), 5)
        self.assertEqual(self.calls, [self.b])
        self.assertEqual(self.states(self.a, self.b, review), ['Todo', 'In Review', 'In Review'])
        self.assertEqual(shift.claims.spent(), 1)
        self.assertEqual(shift.claims.active(), [])

    async def test_budget_change_during_acceptance_rolls_back_without_launch(self):
        shift = self.shift()
        transition = self.board.transition

        def board_transition(issue, expected, state):
            transition(issue, expected, state)
            if issue == self.a and state == 'In Progress':
                self.assertTrue(shift.claims.spend(shift.limit, shift.limit))

        self.board.transition = board_transition
        for gate in self.release.values():
            gate.set()
        await asyncio.wait_for(shift.run(), 5)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.states(self.a, self.b), ['Todo', 'Todo'])
        self.assertEqual(shift.claims.active(), [])
        self.assertIn(f'{shift.limit} of {shift.limit} turns spent', shift.preview())

    async def test_invalid_prerequisite_evidence_blocks_preview_and_spending(self):
        self.board.cards[self.b]['blockers'] = [self.a]
        shift = self.shift()
        self.release[self.a].set()
        self.release[self.b].set()
        await asyncio.wait_for(shift.run(), 5)
        self.board.transition(self.a, 'In Review', 'Done')
        handoff = self.root / (shift.latest(self.a)['run'] + '.txt')
        valid = handoff.read_text()
        handoff.write_text('fixture private invalid evidence')

        preview = shift.preview()
        self.assertIn('B: prerequisite evidence unavailable', preview)
        self.assertNotIn('fixture private', preview)
        await asyncio.wait_for(shift.run(), 5)
        self.assertEqual(self.calls, [self.a])
        self.assertEqual(shift.claims.spent(), 1)
        self.assertEqual(self.states(self.b), ['Todo'])
        self.assertNotIn('fixture private', str(self.board.messages))

        handoff.write_text(valid)
        await asyncio.wait_for(shift.run(), 5)
        self.assertEqual(self.calls, [self.a, self.b])
        self.assertEqual(self.states(self.b), ['In Review'])

    async def test_uncertain_publication_blocks_task_and_its_paths(self):
        overlap = self.add('Overlap', 'src/nested')
        shift = self.shift()
        store = shift.claims.store
        store.save('CREATE TABLE factory_promotion (project TEXT, issue TEXT, complete INTEGER)')
        store.save('INSERT INTO factory_promotion VALUES (?, ?, 0)', shift.claims.project, self.a)
        for gate in self.release.values():
            gate.set()

        preview = shift.preview()
        await asyncio.wait_for(shift.run(), 5)
        self.assertEqual(self.calls, [self.b])
        self.assertEqual(self.states(self.a, overlap), ['Todo', 'Todo'])
        self.assertIn('A: publication unresolved', preview)
        self.assertIn('Overlap: overlapping scope', preview)

        store.save('UPDATE factory_promotion SET complete=1')
        await asyncio.wait_for(shift.run(), 5)
        self.assertEqual(self.calls, [self.b, self.a])
        self.assertEqual(self.states(self.a, overlap), ['In Review', 'Todo'])

    async def test_board_read_failure_does_not_cancel_running_worker(self):
        d = self.add('D', 'checks')
        shift = self.shift()
        read = self.board.read
        fault, loop = asyncio.Event(), asyncio.get_running_loop()

        def board_read():
            if (self.board.cards[self.b]['state'] == 'In Review' and not fault.is_set()
                    and all(row['issue'] != self.b for row in shift.claims.active())):
                loop.call_soon_threadsafe(fault.set)
                raise WorkerError('Fixture board outage')
            return read()

        async with self.running_shift(shift) as task:
            self.board.read = board_read
            self.release[self.b].set()
            await asyncio.wait_for(fault.wait(), 5)
            self.assertEqual(self.running, 1)
            self.release[self.a].set()
            self.release[d].set()
            await asyncio.wait_for(task, 5)
        self.assertCountEqual(self.calls, [self.a, self.b, d])
        self.assertEqual(self.cancelled, {self.a: False, self.b: False, d: False})
        self.assertEqual(self.states(self.a, self.b, d), ['In Review'] * 3)
