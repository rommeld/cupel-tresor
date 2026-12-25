"""One factory shift through the real scheduler and durable store, without live accounts."""

import asyncio
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
import uuid

from demo import DemoBoard
from factory import Shift, configured_shift, operate, save_patch
from factory_claims import Claims
from linear_agent import Store
from linear_agent_worker import WorkerError
from test_factory_board import APP, BLOCKER, GraphFixture, OTHER, PARENT, WORKSPACE, ref


def uid():
    return str(uuid.uuid4())


class ShiftTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.board = board = DemoBoard()
        self.goal, self.a, self.b = map(board.add, ['Goal', 'A', 'B'])
        self.c = board.add('C', [self.a, self.b])
        self.d = board.add('D')
        self.board.cards[self.d]['priority'] = 4  # Competes for A's paths after A, regardless of UUID.
        self.extra = board.add('Not approved')
        self.project = uid()
        self.options = dict(goal=self.goal, repository='team/code', workers=2, turn_limit=2,
                            tasks={self.a: ['src'], self.b: ['doc'], self.c: ['c'], self.d: ['src/x']})
        self.repos = {'team/code': {}}
        self.calls = []

    def shift(self, run):
        self.claims = Claims(Store(self.root / 'db'), self.project)
        runner = SimpleNamespace(repos=self.repos, revision=self.revision, run=run)
        return Shift(self.board, self.claims, runner, self.root, self.options)

    def revision(self, repo):
        return 'a' * 40

    async def test_watcher_backs_off_recovers_and_sends_one_private_alert(self):
        self.options.update(tasks={self.a: ['src']}, watch_seconds=30, alert_issue=self.extra)
        stop, delays = asyncio.Event(), []
        original = self.board.read

        def disconnected():
            raise WorkerError('unavailable')

        async def run(event, *args):
            self.calls.append(event['issue'])
            return json.dumps(dict(version=1, outcome='clarification_required', question='Private question?')), None

        async def tick(seconds):
            delays.append(seconds)
            if len(delays) == 1:
                self.board.read = original
            if len(delays) == 4:
                stop.set()

        self.board.read = disconnected
        await self.shift(run).watch(stop, sleep=tick)
        self.assertEqual(delays, [60, 30, 30, 30])
        self.assertEqual(self.calls, [self.a])
        self.assertEqual(self.board.cards[self.a]['state'], 'Backlog')
        self.assertNotIn('Private question', str(self.board.messages))
        self.assertEqual(sum('blocked' in msg for msg in self.board.cards[self.extra]['comments']), 1)

    async def test_worker_outcomes_require_valid_evidence(self):
        for answer in ('{}', '{', '{"version":1,"outcome":"completed","evidence":""}',
                       '{"version":1,"outcome":"blocked","peer":"unknown","reason":"wait"}',
                       '{"version":1,"outcome":"verification_failed","reason":"failed check"}',
                       '{"version":1,"outcome":"failed","reason":"failed task"}'):
            with self.subTest(answer=answer):
                async def run(*args):
                    return answer, None

                issue = self.board.add('Invalid')
                self.options.update(tasks={issue: ['src']}, turn_limit=10)
                await self.shift(run).run()
                self.assertEqual(self.board.cards[issue]['state'], 'Backlog')
                self.assertEqual(self.board.cards[issue]['blockers'], [])
                self.assertEqual(self.claims.active(), [])

    async def test_watch_wakes_for_new_approved_child_and_waits_for_review(self):
        self.options.update(tasks={}, child_paths=['src'], workers=1)
        async def run(event, *args):
            self.calls.append(event['issue'])
            return json.dumps(dict(version=1, outcome='completed', evidence='Checked src/colors.py')), None

        shift = self.shift(run)
        stop = asyncio.Event()
        sleeps, notices = [], []
        shift.alerts = SimpleNamespace(update=lambda reasons: notices.append(set(reasons)))

        async def tick(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 1:
                self.assertEqual(self.claims.spent(), 0)
                self.board.cards[self.a]['parent'] = self.goal
            elif len(sleeps) == 2:
                self.assertEqual(self.board.cards[self.a]['state'], 'In Review')
                self.board.cards[self.a]['state'] = 'Done'
                self.board.cards[self.b].update(parent=self.goal, blockers=[self.a])
            else:
                stop.set()

        await shift.watch(stop, sleep=tick)
        self.assertEqual(self.calls, [self.a, self.b])
        self.assertIn({'review'}, notices)
        self.assertEqual(self.claims.spent(), 2)
        self.assertFalse(self.claims.active())

    async def test_dependent_receives_completed_evidence_and_later_input_after_restart(self):
        self.options['tasks'].pop(self.d)
        self.options['turn_limit'] = 3
        async def run(event, *args):
            self.calls.append(event)
            return json.dumps(dict(version=1, outcome='completed', evidence='finding-' + event['issue'])), None

        await self.shift(run).run()
        for issue in (self.a, self.b):
            self.board.cards[issue]['state'] = 'Done'
            self.board.cards[issue]['comments'].append('Approved with correction')
        await self.shift(run).run()
        prompt = self.calls[-1]['text']
        self.assertEqual(self.calls[-1]['issue'], self.c)
        for issue in (self.a, self.b):
            self.assertIn('finding-' + issue, prompt)
        self.assertIn('Approved with correction', prompt)
        self.assertNotIn(self.extra, prompt)

    async def test_unverified_answer_never_advances_or_auto_retries(self):
        self.options.update(tasks={self.a: ['src']}, auto_backlog=True)
        async def run(event, *args):
            self.calls.append(event)
            return 'I cannot verify this. I need more information.', None

        self.board.cards[self.a]['state'] = 'Backlog'
        for _ in range(2):
            await self.shift(run).run()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.board.cards[self.a]['state'], 'Backlog')
        self.assertIn('BLOCKED', self.board.cards[self.a]['comments'][-1])

    def test_setup_resolves_a_goal_without_writing_or_starting_workers(self):
        api = GraphFixture()
        api.issues[PARENT]['identifier'] = 'LAB-1'
        api.issues[BLOCKER]['parent'] = ref(PARENT)
        api.issues[OTHER] = dict(api.issues[PARENT], id=OTHER, identifier='LAB-9')
        api.config = dict(api.config, preflight_repository='team/code', repositories=self.repos)
        output = json.loads(operate(self.root, api, 'setup', 'lab-1', None))['factory']
        self.assertEqual(output['goal'], PARENT)
        self.assertEqual(output['tasks'], {BLOCKER: ['.']})
        self.assertEqual(output['mode'], 'read')
        self.assertEqual(output['turn_limit'], 0)
        self.assertFalse(api.writes)
        with self.assertRaises(WorkerError):
            operate(self.root, api, 'setup', 'OTHER-9', None)

    async def test_parallel_handoff_budget_survives_restart(self):
        both = asyncio.Event()

        async def run(event, repo, revision, session, remember, cancelled):
            self.calls.append(event)
            if len(self.calls) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 2)
            self.assertFalse(cancelled())
            return json.dumps(dict(version=1, outcome='completed', evidence='Check passed in fixture')), None

        shift = self.shift(run)
        preview = shift.preview()
        self.assertIn('overlap', preview.lower())
        self.assertIn('blocked', preview.lower())
        self.assertEqual(self.board.messages, {})
        self.assertEqual(self.claims.spent(), 0)
        await shift.run()
        self.assertEqual(len({event['session'] for event in self.calls}), 2)
        for issue in (self.a, self.b):
            self.assertEqual(self.board.cards[issue]['state'], 'In Review')
            comments = self.board.cards[issue]['comments']
            self.assertEqual(len(comments), 3)
            for name, message in zip(('CLAIM', 'PROGRESS', 'HANDOFF'), comments):
                self.assertIn(name, message)
            self.board.cards[issue]['state'] = 'Done'
        self.assertNotIn('Check passed in fixture', str(self.board.messages))
        for event in self.calls:
            path = self.root / (event['session'] + '.txt')
            self.assertEqual(json.loads(path.read_text())['evidence'], 'Check passed in fixture')
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        restarted = self.shift(run)
        await restarted.run()
        self.assertEqual(self.claims.spent(), 2)
        self.assertEqual(self.claims.active(), [])
        self.assertEqual(len(self.calls), 2)
        for issue in (self.c, self.d, self.extra):
            self.assertEqual(self.board.cards[issue]['state'], 'Todo')
        self.assertIn('Needs review', self.board.cards[self.goal]['comments'][-1])

    async def test_blocker_and_human_cancel_win_over_worker_result(self):
        async def run(event, *args):
            if 'Check A' in event['text']:
                return json.dumps(dict(version=1, outcome='blocked', peer=self.b, reason='Need a decision on color.')), None
            self.board.cards[self.b]['state'] = 'Canceled'
            return 'Late answer', None

        self.board.cards[self.a]['description'] = 'Check A'
        shift = self.shift(run)
        await shift.run()
        self.assertEqual(self.board.cards[self.a]['blockers'], [self.b])
        self.assertEqual(self.board.cards[self.a]['state'], 'Backlog')
        self.assertEqual(self.board.cards[self.b]['state'], 'Canceled')
        self.assertNotIn('Late answer', str(self.board.messages))
        self.assertNotIn('Need a decision on color', str(self.board.messages))

    async def test_claim_and_failure_do_not_publish_paths_or_errors(self):
        async def run(*args):
            raise WorkerError('private-fixture-error')

        self.options['tasks'] = {self.a: ['private-fixture-path']}
        await self.shift(run).run()
        self.assertIn('BLOCKED', self.board.cards[self.a]['comments'][-1])
        self.assertNotIn('private-fixture', str(self.board.messages))

    def test_legacy_reports_stay_local_on_upgrade(self):
        reporter = self.shift(None).reporter
        self.claims.store.save('INSERT INTO factory_report(project,issue,key,body) VALUES(?,?,?,?)',
                               self.project, self.a, f'{self.project}:{self.a}:old', 'private-fixture')
        reporter.post(self.a, 'In review', 'run:handoff')
        self.assertEqual(self.board.cards[self.a]['comments'], ['In review'])

    def test_report_retry_after_restart_never_retargets_or_duplicates_a_comment(self):
        reporter = self.shift(None).reporter
        original = self.board.comment

        def lost_reply(issue, body, key):
            original(issue, body, key)
            raise WorkerError('connection failed after commit')

        self.board.comment = lost_reply
        with self.assertRaisesRegex(WorkerError, 'after commit'):
            reporter.post(self.a, 'In review', 'run-1:handoff')
        self.board.comment = original
        self.options['tasks'].pop(self.a)
        with self.assertRaisesRegex(WorkerError, 'allowlist'):
            self.shift(None).reporter.flush()
        self.options['tasks'][self.a] = ['src']
        restarted = self.shift(None).reporter
        restarted.flush()
        restarted.flush()
        with self.assertRaisesRegex(WorkerError, 'outside'):
            restarted.post(self.extra, 'not authorized', 'run-1:handoff')
        self.assertEqual(self.board.cards[self.a]['comments'], ['In review'])
        self.assertIsNone(self.claims.store.one('SELECT * FROM factory_report'))
        self.assertEqual(self.board.cards[self.extra]['comments'], [])

    async def test_host_reporter_recovers_without_model_and_checks_project_again(self):
        api = GraphFixture()
        api.store = Store(self.root / 'db')
        api.store.save('INSERT INTO installation VALUES(1,?,?,?)', WORKSPACE, APP, '{}')
        api.config = dict(api.config, repositories=self.repos,
                          factory=dict(self.options, goal=PARENT, tasks={BLOCKER: ['src']}))
        self.assertIn('Project turns: 0', operate(self.root, api, 'preview', None, None))
        self.assertFalse(api.writes)
        rejected = configured_shift(self.root, api).reporter

        def unavailable(*args):
            raise WorkerError('Fixture delivery unavailable.')

        rejected.board.comment = unavailable
        with self.assertRaisesRegex(WorkerError, 'delivery unavailable'):
            rejected.post(BLOCKER, 'Still working', 'worker:progress')
        project = api.issues[BLOCKER]['project']
        api.issues[BLOCKER]['project'] = ref(OTHER)
        with self.assertRaises(WorkerError):
            configured_shift(self.root, api).reporter.flush()
        self.assertFalse(api.writes)
        api.issues[BLOCKER]['project'] = project
        restarted = configured_shift(self.root, api).reporter
        api.lose.add('BoardComment')
        errors = []
        task = asyncio.create_task(restarted.deliver(lambda *args: errors.append(args)))
        try:
            async with asyncio.timeout(3):
                while api.store.one('SELECT * FROM factory_report'):
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(errors, [])
        self.assertEqual(len(api.writes), 1)
        self.assertEqual(api.comments[BLOCKER][0]['body'], 'Still working')

    async def test_pause_and_reconcile_require_explicit_requeue(self):
        shift = self.shift(None)
        shift.pause.touch()
        self.assertIn('paused', await shift.run())
        self.assertEqual(self.claims.spent(), 0)
        self.board.cards[self.a]['state'] = 'In Progress'
        run = self.claims.acquire(self.a, 'worker-1', 60)
        with self.assertRaises(WorkerError):
            shift.reconcile(run)
        self.claims.store.save('UPDATE factory_claim SET expires=0 WHERE run=?', run)
        self.assertIn('stale', shift.preview())
        shift.reconcile(run)
        self.assertEqual(self.board.cards[self.a]['state'], 'Backlog')
        self.assertEqual(self.claims.active(), [])

    async def test_plan_proposes_before_creating_and_rechecks_approval(self):
        async def run(event, repo, revision, session, remember, cancelled):
            return json.dumps(dict(repo=repo, tasks=[dict(key='one', title='Find the color',
                              description='Acceptance test: name the color', milestone=self.board.milestones[0],
                              paths=['src'], priority=2, depends_on=[])])), None

        shift = self.shift(run)
        before = set(self.board.cards)
        await shift.plan()
        self.assertEqual(before, set(self.board.cards))
        self.assertNotIn('Find the color', str(self.board.messages))
        proposal = next(self.root.glob('*.json'))
        scopes = json.loads(shift.apply(proposal.name))['tasks']
        self.assertEqual(list(scopes.values()), [['src']])
        self.assertEqual(self.board.cards[next(iter(scopes))]['state'], 'Todo')
        self.assertEqual(self.claims.spent(), 1)
        self.board.cards[self.goal]['title'] = 'new goal'
        with self.assertRaisesRegex(WorkerError, 'goal changed'):
            shift.apply(proposal.name)

    def test_patch_for_review_applies_to_original(self):
        repo = self.root / 'test'
        repo.mkdir()
        (repo / 'old').write_text('before\n')
        for args in (['init', '-q'], ['add', 'old'], ['-c', 'user.email=a@example.invalid', '-c', 'user.name=A',
                     '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', 'commit', '-qm', 'fixture']):
            subprocess.run(['git', *args], cwd=repo, check=True)
        path = self.root / 'work.patch'
        save_patch(path, repo / '.git', 'HEAD', [('old', '100644', b'after\n'), ('new', '100644', b'\x00')])
        subprocess.run(['git', 'apply', '-p2', str(path)], cwd=repo, check=True)
        self.assertEqual((repo / 'old').read_text(), 'after\n')
        self.assertEqual((repo / 'new').read_bytes(), b'\x00')
