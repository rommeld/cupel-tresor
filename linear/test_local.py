"""Offline integration coverage for the trusted local CLI."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest


CLI = Path(__file__).with_name('local.py').resolve()


class LocalTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir='/tmp'))).resolve()
        bin_dir = root / 'bin'
        bin_dir.mkdir()
        self.repo = root / 'repo'
        self.repo.mkdir()
        self.calls = root / 'calls'
        self.calls.mkdir()
        self.state = self.repo / '.git' / 'tresor-local'
        self.env = dict(PATH=os.pathsep.join((str(bin_dir), str(Path(sys.executable).parent), os.defpath)),
                        HOME=str(root), CUPEL_HOME=str(root / 'cupel-home'), TMPDIR=str(root),
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0',
                        PYTHONDONTWRITEBYTECODE='1', LC_ALL='C')
        self.git('init', '-q', '-b', 'main')
        for name in ('alpha', 'beta', 'gamma'):
            (self.repo / f'{name}.txt').write_text('original\n')
        self.git('add', '.')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 '-c', 'commit.gpgsign=false', '-c', f'core.hooksPath={os.devnull}', 'commit', '-qm', 'Fixture')
        fake = bin_dir / 'cupel'
        fake.write_text(f'#!{sys.executable}\n' + textwrap.dedent('''\
            import json
            import os
            from pathlib import Path
            import subprocess
            import sys
            import time
            import uuid

            root = Path(__file__).resolve().parents[1]
            cwd = Path.cwd().resolve()
            marker = root / 'calls' / cwd.name
            marker.touch(exist_ok=False)
            assert '--plain' in sys.argv[1:]
            trajectory = Path(sys.argv[sys.argv.index('--trajectory') + 1])
            assert cwd.parent == root / 'repo/.git/tresor-local/worktrees', cwd
            assert str(uuid.UUID(cwd.name)) == cwd.name
            assert subprocess.run(['git', 'symbolic-ref', '-q', 'HEAD']).returncode == 1
            prompt = sys.stdin.read()
            names = [name for name in ('alpha', 'beta', 'gamma') if f'{name}.txt' in prompt]
            assert len(names) == 1, names
            name, = names
            if name != 'gamma':
                deadline = time.monotonic() + 5
                while len(list((root / 'calls').iterdir())) < 2:
                    if time.monotonic() >= deadline:
                        sys.exit('second worker never started')
                    time.sleep(0.01)

            if name == 'gamma' and (reason := os.environ.get('FIXTURE_BLOCKED_REASON')):
                (root / 'blocked-prompt').write_text(prompt)
                outcome = dict(version=1, outcome='blocked', reason=reason)
            else:
                Path(f'{name}.txt').write_text(f'updated {name}\\n')
                outcome = dict(version=1, outcome='completed', evidence=f'Updated {name}')
            marker.write_text(name)
            print('cupel - fixture (fixture)')
            print(f"tools: read, grep, apply_patch, bash, jobs | cwd: {cwd} | 'exit' to quit\\n")
            print(f'\\n[read {name}.txt]')
            chatter = json.dumps({'unrelated': 'tool output'})
            print(chatter)
            with trajectory.open('x') as file:
                json.dump(dict(schema_version='ATIF-v1.7', session_id=cwd.name,
                               agent=dict(name='cupel', version='fixture', model_name='fixture'), steps=[
                    dict(step_id=1, source='user', message=prompt),
                    dict(step_id=2, source='agent', message='',
                         tool_calls=[dict(tool_call_id='read', function_name='read', arguments=dict(path=f'{name}.txt'))],
                         observation=dict(results=[dict(source_call_id='read', content=chatter)])),
                    dict(step_id=3, source='agent', message=json.dumps(outcome)),
                ]), file)
            '''))
        fake.chmod(0o700)

    def command(self, *args, check=True):
        result = subprocess.run(args, cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=20)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout)
        return result

    def git(self, *args):
        return self.command('git', *args).stdout.strip()

    def local(self, *args, check=True):
        return self.command(sys.executable, str(CLI), '--repo', str(self.repo), *args, check=check)

    def test_trust_parallel_review_and_persistent_turn_cap(self):
        head = self.git('rev-parse', 'HEAD')
        self.local('add', 'Fixture Alpha', '--path', 'alpha.txt')
        self.local('add', 'Fixture Beta', '--path', 'beta.txt')
        preview = self.local('preview').stdout
        for issue in ('LOCAL-1', 'LOCAL-2'):
            self.assertIn(issue, preview)
        self.assertEqual(list(self.calls.iterdir()), [])

        run = ('run', '--turn-limit', '2', '--workers', '2')
        refused = self.local(*run, check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('--trust-local', refused.stdout)
        self.assertEqual(list(self.calls.iterdir()), [])

        self.local(*run, '--trust-local')
        self.assertTrue(self.state.is_dir())
        calls = {marker.name for marker in self.calls.iterdir()}
        self.assertCountEqual([marker.read_text() for marker in self.calls.iterdir()], ['alpha', 'beta'])
        status = self.local('status').stdout
        for issue in ('LOCAL-1', 'LOCAL-2'):
            self.assertTrue(any(issue in line and 'review' in line.lower() for line in status.splitlines()), status)
        for title in ('Fixture Alpha', 'Fixture Beta'):
            self.assertNotIn(title, preview)
            self.assertNotIn(title, status)

        self.local('add', 'Fixture Gamma', '--path', 'gamma.txt')
        self.local(*run, '--trust-local')
        self.assertEqual({marker.name for marker in self.calls.iterdir()}, calls)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('symbolic-ref', '--short', 'HEAD'), 'main')
        self.assertEqual(self.git('status', '--porcelain', '--untracked-files=all'), '')

    def test_blocked_worker_prompt_and_private_handoff(self):
        reason = 'Fixture needs an operator decision.'
        self.env['FIXTURE_BLOCKED_REASON'] = reason
        self.local('add', 'Fixture Blocked', '--path', 'gamma.txt')
        self.local('add', 'Fixture Dependent', '--path', 'alpha.txt', '--after', 'LOCAL-1')
        run = self.local('run', '--trust-local', '--turn-limit', '1').stdout

        marker, = self.calls.iterdir()
        self.assertEqual(marker.read_text(), 'gamma')
        status = self.local('status').stdout
        self.assertRegex(status, r'(?m)^LOCAL-1\b[^\n]*\bBacklog\b')
        self.assertNotIn(reason, run + status)
        handoff = self.state / f'{marker.name}.txt'
        self.assertEqual(json.loads(handoff.read_text()), dict(version=1, outcome='blocked', reason=reason))
        self.assertEqual(handoff.stat().st_mode & 0o077, 0)
        with closing(sqlite3.connect((self.state / 'local.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
            blockers, = db.execute('SELECT blockers FROM local_issue WHERE number=1').fetchone()
        self.assertEqual(json.loads(blockers), [])
        prompt = (self.calls.parent / 'blocked-prompt').read_text().lower()
        self.assertTrue('blocked: include reason' in prompt, 'Worker prompt must request a blocked reason')
        self.assertFalse('optionally include peer' in prompt, 'Worker prompt still offers a peer option')
