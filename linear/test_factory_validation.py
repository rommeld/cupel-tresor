import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from demo import DemoBoard
from factory import Shift
from factory_claims import Claims
from linear_agent import Store
from linear_agent_worker import Runner, WorkerError


class WorkerValidationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.board = DemoBoard()
        self.goal, self.issue = self.board.add('Goal'), self.board.add('Task')
        self.claims = Claims(Store(self.root / 'db'), 'fixture-project')
        self.options = dict(goal=self.goal, repository='team/code', tasks={self.issue: ['src']}, turn_limit=1)

    async def test_real_runner_requires_untruncated_answer_before_advancing(self):
        answer = json.dumps(dict(version=1, outcome='completed', evidence='Fixture passed'))
        runner = Runner(self.root, None, {'team/code': {'mirror': self.root}}, None)
        runner.revision = lambda _: 'fixture'

        async def turn(*args, **kwargs):
            if kwargs.get('untruncated'):
                raise WorkerError('Incomplete fixture answer.')
            return answer

        runner._turn = turn
        shift = Shift(self.board, self.claims, runner, self.root, self.options)
        with patch('linear_agent_worker.snapshot'):
            event = dict(session='fixture', text='Fixture prompt')
            args = ('team/code', 'fixture', None, lambda _: None, lambda: False)
            self.assertEqual(await runner.run(event, *args), (answer, None))
            with self.assertRaisesRegex(WorkerError, 'Incomplete fixture answer'):
                await runner.run(event | {'untruncated': True}, *args)
            await shift.run()
        self.assertEqual(self.board.cards[self.issue]['state'], 'Backlog')

    async def test_invalid_outcomes_stay_private_and_do_not_advance(self):
        for answer, extra in (
            ('{"version":1,"version":1,"outcome":"completed","evidence":"Fixture diagnostic"}', None),
            ('{"version":2,"outcome":"completed","evidence":"Fixture diagnostic"}', None),
            ('{"version":1,"outcome":"completed","evidence":"Fixture diagnostic"}', 'unexpected metadata'),
        ):
            with self.subTest(answer=answer, extra=extra):
                async def run(*args):
                    return answer, extra

                runner = SimpleNamespace(run=run, repos={'team/code': {}}, revision=lambda _: 'fixture')
                shift = Shift(self.board, self.claims, runner, self.root,
                              self.options | {'turn_limit': self.claims.spent() + 1})
                self.board.cards[self.issue]['state'] = 'Todo'
                await shift.run()
                row = shift.latest(self.issue)
                self.assertEqual(self.board.cards[self.issue]['state'], 'Backlog')
                self.assertEqual(row['outcome'], 'failed')
                self.assertNotIn('Fixture diagnostic', str(self.board.messages))
                self.assertIn('Fixture diagnostic', (self.root / f"{row['run']}.txt").read_text())

    async def test_progress_failure_does_not_fail_valid_work(self):
        async def run(*args):
            return json.dumps(dict(version=1, outcome='completed', evidence='Fixture diagnostic')), None

        runner = SimpleNamespace(run=run, repos={'team/code': {}}, revision=lambda _: 'fixture')
        shift = Shift(self.board, self.claims, runner, self.root, self.options)
        comment = self.board.comment

        def unavailable(issue, body, key):
            if 'PROGRESS' in body:
                raise WorkerError('Fixture reporting failure.')
            return comment(issue, body, key)

        self.board.comment = unavailable
        await shift.run()
        row = shift.latest(self.issue)
        self.assertEqual(self.board.cards[self.issue]['state'], 'In Review')
        self.assertIsNotNone(self.claims.store.one('SELECT 1 FROM factory_report WHERE body LIKE ?', '%PROGRESS%'))
        self.assertNotIn('Fixture diagnostic', str(self.board.messages))
        self.assertIn('Fixture diagnostic', (self.root / f"{row['run']}.txt").read_text())
