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


class HandoffTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.board = DemoBoard()
        self.goal, self.a, self.b = map(self.board.add, ('Goal', 'Dependent', 'Peer'))
        self.board.cards[self.b]['state'] = 'Backlog'
        self.tasks = {self.a: ['src'], self.b: ['checks']}
        self.results = {}
        self.prompts = {}

    def shift(self, *, project='fixture', repo='fixture/code', tasks=None):
        async def worker(event, *_):
            issue = event['issue']
            self.prompts[issue] = json.loads(event['text'].splitlines()[-1])
            return json.dumps(dict(version=1, **self.results[issue])), None

        claims = Claims(Store(self.root / 'db'), project)
        runner = SimpleNamespace(repos={repo: {}}, revision=lambda _: 'fixture-base', run=worker)
        return Shift(self.board, claims, runner, self.root, dict(goal=self.goal, repository=repo,
                     turn_limit=10, tasks=self.tasks if tasks is None else tasks))

    def request(self, question):
        self.results[self.a] = dict(outcome='blocked', peer=self.b, reason=question)

    def answer(self, evidence, decision):
        self.results[self.b] = dict(outcome='completed', evidence=evidence, decisions=[decision])

    async def test_peer_question_and_latest_resolution_survive_restarts(self):
        self.request('Which fixture mode applies?')
        await self.shift().run()
        self.assertEqual(self.board.cards[self.a]['blockers'], [self.b])
        waiting = self.shift().latest(self.a)
        cards = self.board.read()
        self.assertFalse(self.shift().peer_resolved(cards[self.a], cards))

        self.board.transition(self.b, 'Backlog', 'Todo')
        self.answer('First result.', 'Use mode one.')
        await self.shift().run()
        self.assertEqual(self.prompts[self.b].get('peer_requests'), [dict(
            issue=self.a, run=waiting['run'], question='Which fixture mode applies?')])

        self.board.transition(self.b, 'In Review', 'Todo')
        self.answer('Replacement result.', 'Use mode two.')
        await self.shift().run()
        self.board.comment(self.b, 'Apply mode two only to the fixture.', 'fixture-review')
        self.board.transition(self.b, 'In Review', 'Done')
        cards = self.board.read()
        self.assertTrue(self.shift().peer_resolved(cards[self.a], cards))
        self.assertFalse(self.shift(tasks={self.a: ['src']}).peer_resolved(cards[self.a], cards))
        self.board.transition(self.a, 'Backlog', 'Todo')
        self.results[self.a] = dict(outcome='completed', evidence='Applied the resolution.')
        await self.shift().run()

        evidence, = self.prompts[self.a]['prerequisites']
        self.assertEqual(evidence['run'], self.shift().latest(self.b)['run'])
        self.assertEqual(evidence['result'], dict(version=1, **self.results[self.b]))
        self.assertIn('Apply mode two only to the fixture.', evidence['comments'])
        self.assertNotIn('First result.', json.dumps(evidence))
        for private in ('Which fixture mode applies?', 'Replacement result.', 'Use mode two.'):
            self.assertNotIn(private, str(self.board.messages))

    async def test_peer_answer_automatically_resumes_dependent_once_after_restart(self):
        self.board.transition(self.a, 'Todo', 'Backlog')
        self.board.transition(self.b, 'Backlog', 'Todo')
        question = 'Which fixture branch should I use?'
        self.results[self.b] = dict(outcome='blocked', peer=self.a, reason=question)
        await self.shift().run()
        blocked = self.shift().latest(self.b)
        self.assertEqual(self.board.cards[self.b]['state'], 'Backlog')

        self.board.transition(self.a, 'Backlog', 'Todo')
        self.results[self.a] = dict(outcome='completed', evidence='Superseded fixture result.')
        await self.shift().run()
        self.assertEqual(self.prompts[self.a]['peer_requests'], [
            dict(issue=self.b, run=blocked['run'], question=question)])
        self.board.transition(self.a, 'In Review', 'Todo')
        self.results[self.a] = dict(outcome='completed', evidence='The fixture check selected alpha.',
                                    decisions=['Use alpha.'])
        await self.shift().run()
        revised = self.shift().latest(self.a)
        too_long = 'oversized fixture history ' * 1200
        correction = 'Apply alpha only to the fixture.'
        self.board.comment(self.a, too_long, 'fixture-history')
        self.board.transition(self.a, 'In Review', 'Done')
        self.board.comment(self.a, correction, 'fixture-correction')

        handoff = self.root / (revised['run'] + '.txt')
        hidden = handoff.rename(handoff.with_suffix('.hidden'))
        for invalid in ('missing', 'stale'):
            if invalid == 'stale':
                hidden.rename(handoff)
                self.board.cards[self.a]['description'] = 'Changed fixture scope.'
            with self.subTest(evidence=invalid):
                await self.shift().run()
                self.assertEqual(self.shift().claims.spent(), 3)
                self.assertEqual(self.shift().latest(self.b), blocked)
        self.board.cards[self.a]['description'] = 'Check color'

        await self.shift().run()
        retry = self.shift().latest(self.b)
        self.assertNotEqual(retry['run'], blocked['run'])
        self.assertEqual(self.board.cards[self.b]['state'], 'Backlog')
        for _ in range(2):
            await self.shift().run()
        self.assertEqual(self.shift().latest(self.b), retry)
        self.assertEqual(self.shift().claims.spent(), 4)

        context = self.prompts[self.b]
        evidence, = context['prerequisites']
        self.assertEqual(evidence['run'], revised['run'])
        self.assertEqual(evidence['result'], dict(version=1, **self.results[self.a]))
        self.assertIn(correction, evidence['comments'])
        self.assertTrue(context['history_omitted'])
        self.assertNotIn('oversized fixture history', json.dumps(context))
        self.assertNotIn('Superseded fixture result.', json.dumps(context))
        notices = [body for key, body in self.board.messages.items() if key.startswith('final:')]
        self.assertCountEqual([body.split(':', 1)[0] for body in notices],
                              ['HELP', 'HELP', 'BLOCKED', 'BLOCKED', 'HANDOFF', 'HANDOFF'])
        for text in (question, 'Superseded fixture result.', 'The fixture check selected alpha.', 'Use alpha.'):
            self.assertNotIn(text, str(self.board.messages))

    async def test_old_peer_completion_cannot_trigger_another_resume(self):
        self.board.transition(self.b, 'Backlog', 'Todo')
        self.answer('Old result.', 'Use mode one.')
        self.request('Which fixture mode applies?')
        await self.shift().run()
        self.board.transition(self.b, 'In Review', 'Done')
        self.board.transition(self.a, 'Backlog', 'Todo')
        await self.shift().run()
        cards = self.board.read()
        self.assertEqual(cards[self.a]['state'], 'Backlog')
        self.assertFalse(self.shift().peer_resolved(cards[self.a], cards))

    async def test_prerequisite_rejects_changed_scope_and_missing_replacement(self):
        self.board.block(self.a, self.b)
        self.board.transition(self.b, 'Backlog', 'Todo')
        self.answer('First result.', 'Use mode one.')
        await self.shift().run()
        self.board.transition(self.b, 'In Review', 'Todo')
        self.answer('Replacement result.', 'Use mode two.')
        await self.shift().run()
        self.board.transition(self.b, 'In Review', 'Done')
        cards = self.board.read()
        for shift in (self.shift(repo='fixture/other'), self.shift(project='other'),
                      self.shift(tasks=self.tasks | {self.b: ['different']})):
            with self.assertRaises(WorkerError):
                shift.prompt(cards[self.a], cards)
        shift = self.shift()
        (self.root / (shift.latest(self.b)['run'] + '.txt')).unlink()
        with self.assertRaisesRegex(WorkerError, 'Invalid factory handoff'):
            shift.prompt(cards[self.a], cards)
        shift.claims.store.save('DROP TABLE factory_handoff_scope')
        with self.assertRaisesRegex(WorkerError, 'stale factory handoff scope'):
            shift.prompt(cards[self.a], cards)
