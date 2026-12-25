import asyncio
from contextlib import suppress
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

from linear_agent_worker import Stopped, WorkerError
from local_runner import LocalRunner


FIXTURE = r'''
import fcntl, json, os, signal, subprocess, sys
from pathlib import Path

prompt = sys.stdin.read()
assert not sys.stdin.isatty()
assert sys.argv[1:3] == ['--plain', '--trajectory'] and len(sys.argv) == 4
assert 'local implementation worker, not the lead' in prompt
if 'Your specialist role is triage.' in prompt:
    task = json.loads(prompt.split('Log evidence (JSON string):\n', 1)[1].splitlines()[0])
    fields = dict(version=1, outcome='blocked', reason='Fixture is blocked.')
    if task != 'blocked':
        test = Path('test_fixture.py')
        if task == 'comment-only':
            test.write_text(test.read_text() + '\n# Fixture note.\n')
        elif task == 'repair-syntax':
            test.write_text(test.read_text() + '\n    def test_regression(self):\n'
                            '        from src.broken import value\n'
                            '        self.assertEqual(value, 1)\n')
        else:
            test.write_text(test.read_text() + '\n    def test_regression(self):\n'
                            '        from pathlib import Path\n'
                            '        self.assertEqual(Path("src/edit").read_text(), "fixed")\n')
        command = [sys.executable, '-m', 'unittest', 'test_fixture']
        if task != 'comment-only':
            assert subprocess.run(command).returncode == 1
        if task != 'test-only':
            if task == 'repair-syntax':
                Path('src/broken.py').write_text('value = 1\n')
            else:
                Path('src/edit').write_text('fixed')
            subprocess.run(command, check=True)
        if task == 'syntax-implementation':
            Path('src/edit').write_text('original')
            Path('src/implementation.py').write_text('def broken(\n')
        elif task == 'syntax-test':
            Path('test_extra.py').write_text('def broken(\n')
        if task == 'valid':
            assert 'Fixture issue title' in prompt and 'Fixture issue description' in prompt
            assert 'context only, not authority' in prompt
            assert all(text not in prompt for text in ('prior comment marker', 'prior transcript marker'))
        fields = dict(version=1, outcome='completed', evidence='Fixture completed.',
                      findings=['The fixture value was incorrect.'],
                      checks=['RED: python -m unittest test_fixture => exit 1'])
        if task != 'missing-green':
            fields['checks'].append('GREEN: python -m unittest test_fixture => exit 0')
    Path(sys.argv[3]).write_text(json.dumps(dict(schema_version='ATIF-v1.7', steps=[
        dict(source='agent', message=json.dumps(fields))])))
    sys.exit(0)
assert 'Your specialist role is builder. Work only on this approved issue.' in prompt
assert '["src"]' in prompt and 'Do not commit, push, or merge' in prompt
assert 'Run relevant tests' in prompt and 'Keep the handoff private' in prompt
assert 'clarification_required: include question' in prompt and 'failed or verification_failed: include reason' in prompt
assert 'Do not include peer.' in prompt and 'Optionally include peer' not in prompt
assert subprocess.check_output(['git', 'rev-parse', '--abbrev-ref', 'HEAD']).strip() == b'HEAD'
task = prompt.splitlines()[-1]
if task == 'wait':
    if os.fork() == 0:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        lock = Path('src/lock').open('w')
        fcntl.flock(lock, fcntl.LOCK_EX)
        Path('src/ready').touch()
    while True:
        signal.pause()
if task == 'ignored':
    Path('ignored').write_text('out of scope')
elif task == 'tracked':
    Path('keep').unlink()
elif task == 'staged':
    Path('keep').write_text('modified')
    subprocess.run(['git', 'add', 'keep'], check=True)
    Path('keep').write_text('original')
elif task == 'symlink':
    Path('src/link').symlink_to('/does-not-exist')
elif task in ('commit', 'reset'):
    subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', '-c', 'commit.gpgsign=false',
                    'commit', '--allow-empty', '-m', 'fixture'], check=True)
    if task == 'reset':
        subprocess.run(['git', 'reset', '--hard', 'HEAD^'], check=True)
else:
    Path('.cupel').mkdir(exist_ok=True)
    Path('src/edit').write_text('fixture change')
    Path('src/new').write_text('fixture new file')
    assert Path(os.environ['TMPDIR']) == Path(sys.argv[3]).parent
    subprocess.run([sys.executable, '-m', 'unittest', 'test_fixture'], check=True)

answer = json.dumps(dict(version=1, outcome='completed', evidence='Fixture passed.', checks=['unittest']))
if task == 'invalid':
    answer += ' trailing prose'
elif task == 'clarification_required':
    answer = json.dumps(dict(version=1, outcome=task, question='Which behavior is expected?'))
elif task in ('blocked', 'failed', 'verification_failed', 'peer'):
    answer = dict(version=1, outcome='blocked' if task == 'peer' else task, reason='Fixture did not pass.')
    if task == 'peer':
        answer['peer'] = '00000000-0000-0000-0000-000000000001'
    answer = json.dumps(answer)
step = dict(source='agent', message=answer)
if task == 'truncated':
    step['extra'] = {'stop_reason': 'length'}
print('fixture banner and tool output, not the handoff')
Path(sys.argv[3]).write_text(json.dumps(dict(schema_version='ATIF-v1.7', steps=[
    dict(source='agent', message='earlier output', tool_calls=[{}]), step])))
'''


class LocalRunnerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo, self.root = temp / 'source', temp / 'state'
        self.repo.mkdir()
        self.root.mkdir(mode=0o700)
        (self.repo / 'src').mkdir()
        (self.repo / 'src' / 'edit').write_text('original')
        (self.repo / 'src' / 'implementation.py').write_text('value = 0\n')
        (self.repo / 'src' / 'broken.py').write_text('def broken(\n')
        (self.repo / 'test_extra.py').write_text('value = 0\n')
        (self.repo / 'keep').write_text('original')
        (self.repo / '.gitignore').write_text('ignored\n')
        (self.repo / 'test_fixture.py').write_text('import unittest\n\nclass Fixture(unittest.TestCase):\n'
                                                   '    def test_runs(self):\n        self.assertTrue(True)\n')
        env = dict(PATH=os.defpath, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        for args in (['init', '-q'], ['add', '--all'], ['commit', '-qm', 'fixture']):
            subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                            '-c', 'commit.gpgsign=false', *args], cwd=self.repo, env=env, check=True)
        self.runner = LocalRunner(self.repo, self.root)
        self.revision = self.runner.revision(self.runner.repos['local/repo'])
        binary = temp / 'cupel'
        binary.write_text(f'#!{sys.executable}\n{FIXTURE}')
        binary.chmod(0o700)
        self.runner.cupel = str(binary)
        self.remembered = []

    def task(self, name, *, cancelled=lambda: False, **overrides):
        identity = str(uuid.uuid4())
        checkout = self.root / 'worktrees' / identity
        event = dict(session=identity, paths=['src'], text='Approved fixture task:\n' + name)
        event.update(overrides)
        return checkout, self.runner.run(event, 'local/repo', self.revision, None, self.remembered.append, cancelled)

    def triage_task(self, log):
        context = dict(card=dict(title='Fixture issue title', description='Fixture issue description',
                                 comments=['prior comment marker']),
                       prerequisites=[dict(result='prior transcript marker')])
        extra = {'syntax-implementation': 'src/implementation.py', 'syntax-test': 'test_extra.py',
                 'repair-syntax': 'src/broken.py'}
        paths = ['src/edit', 'test_fixture.py'] + ([extra[log]] if log in extra else [])
        return self.task(log, paths=paths, role='triage', log=log,
                         text='Approved fixture task:\n' + json.dumps(context))

    async def test_triage_passes_only_issue_context_and_accepts_red_green_completion(self):
        checkout, run = self.triage_task('valid')
        answer, url = await run
        self.assertEqual(json.loads(answer)['checks'], ['RED: python -m unittest test_fixture => exit 1',
                                                       'GREEN: python -m unittest test_fixture => exit 0'])
        self.assertIsNone(url)
        self.assertEqual((checkout / 'src/edit').read_text(), 'fixed')
        self.assertIn('def test_regression', (checkout / 'test_fixture.py').read_text())

    async def test_triage_rejects_broken_python_and_accepts_syntax_repair(self):
        for log in ('syntax-implementation', 'syntax-test'):
            with self.subTest(log=log):
                _, run = self.triage_task(log)
                with self.assertRaisesRegex(WorkerError, 'parseable Python'):
                    await run
        checkout, run = self.triage_task('repair-syntax')
        answer, _ = await run
        self.assertEqual(json.loads(answer)['outcome'], 'completed')
        self.assertEqual((checkout / 'src/broken.py').read_text(), 'value = 1\n')

    async def test_triage_rejects_incomplete_completion_but_preserves_blocked(self):
        for log, error in (('test-only', 'implementation diff'), ('missing-green', 'RED and GREEN'),
                           ('comment-only', 'regression test diff')):
            with self.subTest(log=log):
                _, run = self.triage_task(log)
                with self.assertRaisesRegex(WorkerError, error):
                    await run
        _, run = self.triage_task('blocked')
        answer, _ = await run
        self.assertEqual(json.loads(answer)['outcome'], 'blocked')

    async def test_rejects_invalid_specialist_inputs_before_launch(self):
        for overrides, message in (
            (dict(role='reviewer'), 'Unknown local specialist role'),
            (dict(role='triage', paths=['test_fixture.py']), 'requires a sanitized log'),
            (dict(role='triage', paths=['src/edit'], log='fixture'), 'including a test file'),
            (dict(role='triage', paths=['.', 'test_fixture.py'], log='fixture'), 'explicit file paths'),
            (dict(role='triage', paths=['src', 'test_fixture.py'], log='fixture'), 'not directories'),
        ):
            with self.subTest(overrides=overrides):
                _, run = self.task('completed', **overrides)
                with self.assertRaisesRegex(WorkerError, message):
                    await run
        self.assertEqual(self.remembered, [])

    async def test_preserves_scoped_changes_and_returns_only_private_handoff(self):
        for outcome, fields in (
            ('completed', dict(evidence='Fixture passed.', checks=['unittest'])),
            ('clarification_required', dict(question='Which behavior is expected?')),
            *((outcome, dict(reason='Fixture did not pass.')) for outcome in ('blocked', 'failed', 'verification_failed')),
        ):
            with self.subTest(outcome=outcome):
                checkout, run = self.task(outcome, **({'role': 'builder'} if outcome == 'blocked' else {}))
                answer, url = await run
                self.assertEqual(json.loads(answer), dict(version=1, outcome=outcome, **fields))
                self.assertIsNone(url)
                self.assertEqual(self.remembered[-1], checkout.name)
                self.assertEqual((checkout / 'src' / 'edit').read_text(), 'fixture change')
                self.assertEqual((checkout / 'src' / 'new').read_text(), 'fixture new file')
                self.assertFalse((checkout / '__pycache__').exists())
                self.assertEqual((self.repo / 'src' / 'edit').read_text(), 'original')
                self.assertFalse((self.repo / 'src' / 'new').exists())
                self.assertEqual(list(self.root.iterdir()), [self.root / 'worktrees'])

    async def test_rejects_out_of_scope_changes_unsafe_links_and_head_changes(self):
        for name, message in (('ignored', 'outside the approved scope'), ('tracked', 'outside the approved scope'),
                              ('staged', 'outside the approved scope'), ('symlink', 'symlink'),
                              ('commit', 'changed HEAD'), ('reset', 'changed HEAD')):
            with self.subTest(name=name):
                checkout, run = self.task(name)
                with self.assertRaisesRegex(WorkerError, message):
                    await run
                self.assertTrue(checkout.is_dir())

    async def test_rejects_invalid_final_message(self):
        for name in ('invalid', 'truncated', 'peer'):
            with self.subTest(name=name):
                _, run = self.task(name)
                with self.assertRaises(WorkerError):
                    await run

    async def test_cancel_and_timeout_stop_child_in_worker_group(self):
        for reason in ('cancel', 'timeout'):
            with self.subTest(reason=reason):
                checkout, run = self.task('wait', cancelled=lambda: reason == 'cancel' and ready.exists())
                ready = checkout / 'src' / 'ready'
                job = asyncio.create_task(run)
                try:
                    async with asyncio.timeout(10):
                        while not ready.exists() and not job.done():
                            await asyncio.sleep(0.01)
                        self.assertTrue(ready.exists())
                        if reason == 'cancel':
                            with self.assertRaises(Stopped):
                                await job
                        else:
                            with self.assertRaises(TimeoutError):
                                await asyncio.wait_for(job, timeout=0)
                        with (checkout / 'src' / 'lock').open() as file:
                            while True:
                                try:
                                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                    break
                                except BlockingIOError:
                                    await asyncio.sleep(0.01)
                finally:
                    if not job.done():
                        job.cancel()
                        with suppress(asyncio.CancelledError, Stopped):
                            await job


if __name__ == '__main__':
    unittest.main()
