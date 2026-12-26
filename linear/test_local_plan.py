"""Offline CLI approval tests with a disposable checkout and fake Cupel boundary."""

import copy
from contextlib import closing
import errno
import json
import os
from pathlib import Path
import pty
import re
import select
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import tty
import unittest


ROOT = Path(__file__).resolve().parent.parent
TASK = dict(key='parser', title='Fix parser', description='Implement parser.\nAcceptance test: parser passes.',
            priority=2, milestone='00000000-0000-0000-0000-000000000001',
            paths=['src'], depends_on=[])


@unittest.skipUnless(os.name == 'posix', 'Interactive planning requires Unix PTYs')
class LocalPlanCLI(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp).resolve()
        self.repo = self.root / 'repo'
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        self.state = self.repo / '.git' / 'tresor-local'
        self.marker = self.root / 'launched'
        self.fixture = self.root / 'answer.json'
        self.binary = self.root / 'cupel'
        self.binary.write_text(f'#!{sys.executable}\n' +
            'import json, sys\nfrom pathlib import Path\n'
            'prompt = sys.stdin.read()\n'
            f'Path({str(self.marker)!r}).write_text(str(Path.cwd()) + "\\n" + prompt)\n'
            f'Path(sys.argv[3]).write_bytes(Path({str(self.fixture)!r}).read_bytes())\n')
        self.binary.chmod(0o700)
        self.env = dict(os.environ, PATH=os.pathsep.join((str(self.root), str(Path(sys.executable).parent), os.defpath)),
                        PYTHONDONTWRITEBYTECODE='1')
        self.command = [str(ROOT / 'cupel-tresor'), '--repo', str(self.repo), 'plan']
        self.proposal([TASK])

    def proposal(self, tasks, **step_fields):
        answer = json.dumps(dict(repo='local/repo', tasks=tasks))
        self.fixture.write_text(json.dumps(dict(schema_version='ATIF-v1.7', steps=[
            dict(source='agent', message=answer, **step_fields)])))

    def interactive(self, replies, expected=0):
        def queue_snapshot():
            return (self.state.exists(), {str(path.relative_to(self.state)): path.read_bytes()
                    for path in self.state.rglob('*') if path.is_file()})

        before = queue_snapshot()
        master, slave = pty.openpty()
        tty.setcbreak(slave)  # Do not let platform canonical-line limits truncate the bound test.
        process = subprocess.Popen(self.command, stdin=slave, stdout=slave, stderr=slave, env=self.env)
        os.close(slave)
        output = bytearray()

        def receive(needle):
            deadline = time.monotonic() + 10
            while needle not in output:
                remaining = deadline - time.monotonic()
                self.assertGreater(remaining, 0, output.decode(errors='replace'))
                self.assertTrue(select.select([master], [], [], remaining)[0], output)
                try:
                    chunk = os.read(master, 65536)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    chunk = b''
                if not chunk:
                    self.fail('CLI exited before prompt: ' + output.decode(errors='replace'))
                output.extend(chunk)

        try:
            for prompt, reply in replies:
                receive(prompt)
                self.assertEqual(queue_snapshot(), before, 'Queue state changed before approval')
                if callable(reply):
                    reply = reply(output.decode())
                os.write(master, reply)
            deadline = time.monotonic() + 10
            while True:
                remaining = deadline - time.monotonic()
                self.assertGreater(remaining, 0, output.decode(errors='replace'))
                self.assertTrue(select.select([master], [], [], remaining)[0], output)
                try:
                    chunk = os.read(master, 65536)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    break
                if not chunk:
                    break
                output.extend(chunk)
            process.wait(timeout=2)
            self.assertEqual(process.returncode, expected, output.decode(errors='replace'))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            os.close(master)
        return output.decode()

    def planning(self, reply=b'\n', **kwargs):
        return self.interactive([(b'Type TRUST', b'TRUST\n'),
                                 (b'Local goal', b'Fix parser\n'),
                                 (b'Type APPROVE', reply)], **kwargs)

    def test_requires_both_terminal_streams_before_prompting(self):
        master, slave = pty.openpty()
        try:
            for stdin, stdout in ((subprocess.PIPE, subprocess.PIPE),
                                  (slave, subprocess.PIPE), (subprocess.PIPE, slave)):
                with self.subTest(stdin=stdin, stdout=stdout):
                    result = subprocess.run(self.command, stdin=stdin, stdout=stdout,
                                            stderr=subprocess.PIPE, env=self.env, timeout=5)
                    self.assertEqual(result.returncode, 1)
        finally:
            os.close(master)
            os.close(slave)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.state.exists())

    def test_declines_and_pasted_approval_never_write(self):
        self.interactive([(b'Type TRUST', b'no\n')])
        self.assertFalse(self.marker.exists())
        self.interactive([(b'Type TRUST', b'TRUST\n'), (b'Local goal', b'\n')])
        self.assertFalse(self.marker.exists())
        self.planning()
        self.interactive([(b'Type TRUST', b'TRUST\n'),
                          (b'Local goal', b'Fix parser\nAPPROVE\n')])
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.state.exists())

    def test_goal_bound_prevents_planner_launch(self):
        self.interactive([(b'Type TRUST', b'TRUST\n'),
                          (b'Local goal', b'x' * 4001 + b'\n')], expected=1)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.state.exists())

    def test_invalid_or_empty_plans_never_write(self):
        surrogate = copy.deepcopy(TASK)
        surrogate['description'] += '\ud800'
        invalid_path = dict(TASK, paths=['../secret'])
        invalid_dependency = dict(TASK, depends_on=['missing'])
        for tasks, step, expected in (([], {}, 0), ([surrogate], {}, 1),
                                      ([invalid_path], {}, 1), ([invalid_dependency], {}, 1),
                                      ([TASK], {'extra': {'stop_reason': 'length'}}, 1)):
            with self.subTest(tasks=tasks, step=step):
                self.proposal(tasks, **step)
                self.interactive([(b'Type TRUST', b'TRUST\n'),
                                  (b'Local goal', b'Fix parser\n')], expected=expected)
                self.assertFalse(self.state.exists())

        for answer in ('not JSON', '{"repo":"local/repo","tasks":[],"tasks":[]}',
                       json.dumps(dict(repo='other/repo', tasks=[TASK])),
                       json.dumps(dict(repo='local/repo', tasks=[dict(TASK, unexpected=True)]))):
            with self.subTest(answer=answer):
                self.fixture.write_text(json.dumps(dict(schema_version='ATIF-v1.7', steps=[
                    dict(source='agent', message=answer)])))
                self.interactive([(b'Type TRUST', b'TRUST\n'),
                                  (b'Local goal', b'Fix parser\n')], expected=1)
                self.assertFalse(self.state.exists())

    def test_checkout_redirection_after_preview_never_writes(self):
        other = self.root / 'other'
        subprocess.run(['git', 'init', '-q', str(other)], check=True)
        original = self.root / 'original-git'

        def redirect(text):
            (self.repo / '.git').rename(original)
            (self.repo / '.git').symlink_to(other / '.git', target_is_directory=True)
            return re.search(r'Type (APPROVE [0-9a-f]{6})', text)[1].encode() + b'\n'

        self.planning(redirect, expected=1)
        self.assertFalse(self.state.exists())
        self.assertFalse((original / 'tresor-local').exists())
        self.assertFalse((other / '.git' / 'tresor-local').exists())

    def test_oversized_context_is_rejected_before_preview(self):
        self.proposal([dict(TASK, description='x' * 25000 + '\nAcceptance test: passes.')])
        text = self.interactive([(b'Type TRUST', b'TRUST\n'),
                                 (b'Local goal', b'Fix parser\n')], expected=1)
        self.assertNotIn('Validated proposal', text)
        self.assertNotIn('Type APPROVE', text)
        self.assertFalse(self.state.exists())

    def test_database_failure_after_approval_is_private_and_atomic(self):
        snapshot = None

        def approve(text):
            nonlocal snapshot
            # A separate process initializes only this disposable board.
            subprocess.run([sys.executable, '-B', '-c',
                'from pathlib import Path; from local import Store, PROJECT, private_root; '
                'from local_board import LocalBoard; import sys; '
                'b = LocalBoard(Store(private_root(Path(sys.argv[1])) / "local.sqlite3"), PROJECT); '
                'b.add("Existing task", ["docs"])', str(self.repo / '.git')],
                cwd=ROOT / 'linear', env=self.env, check=True)
            with closing(sqlite3.connect(self.state / 'local.sqlite3')) as db, db:
                snapshot = list(db.iterdump())
                db.execute("""CREATE TRIGGER reject_plan BEFORE INSERT ON local_plan_task
                              BEGIN SELECT RAISE(ABORT, 'PRIVATE database detail'); END""")
            return re.search(r'Type (APPROVE [0-9a-f]{6})', text)[1].encode() + b'\n'

        text = self.planning(approve, expected=1)
        self.assertIn('No plan enqueued', text)
        for private in ('PRIVATE database detail', 'Traceback', 'Plan enqueued;'):
            self.assertNotIn(private, text)
        with closing(sqlite3.connect(self.state / 'local.sqlite3')) as db, db:
            db.execute('DROP TRIGGER reject_plan')
            self.assertEqual(list(db.iterdump()), snapshot)
        self.assertFalse((self.state / 'worktrees').exists())

    def test_approval_is_fresh_and_admits_exact_plan_without_dispatch(self):
        def approve(text):
            self.assertIn('Validated proposal', text)
            self.assertIn('existing watcher', text)
            self.assertTrue(self.marker.read_text().startswith(str(self.repo) + '\n'))
            self.assertIn('explicitly assigned local planner', self.marker.read_text())
            return re.search(r'Type (APPROVE [0-9a-f]{6})', text)[1].encode() + b'\n'

        text = self.planning(approve)
        with sqlite3.connect(self.state / 'local.sqlite3') as db:
            rows = db.execute('SELECT goal, task FROM local_plan_task').fetchall()
        self.assertEqual([(goal, json.loads(task)) for goal, task in rows], [('Fix parser', TASK)])
        self.assertFalse((self.state / 'worktrees').exists())
        self.assertNotIn('--turn-limit 1', text)
        clean = subprocess.check_output(['git', '-C', str(self.repo), 'status', '--porcelain'])
        self.assertEqual(clean, b'')

    def test_offline_plan_review_acceptance_unblocks_dependent_exactly_once(self):
        self.env = dict(PATH=os.pathsep.join((str(self.root), str(Path(sys.executable).parent), os.defpath)),
                        HOME=str(self.root), CUPEL_HOME=str(self.root / 'cupel-home'), TMPDIR=str(self.root),
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0',
                        PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(self.root), LC_ALL='C')
        # Guard only child processes; a network attempt fails and leaves durable evidence.
        (self.root / 'sitecustomize.py').write_text(textwrap.dedent('''\
            import sys
            from pathlib import Path
            Path(__file__).with_name('offline-guard-loaded').touch()
            def offline(event, args):
                if event in ('socket.connect', 'socket.getaddrinfo', 'http.client.connect'):
                    Path(__file__).with_name('network-attempt').write_text(event)
                    raise RuntimeError('Offline test forbids network access')
            sys.addaudithook(offline)
            '''))

        def command(*args):
            result = subprocess.run(args, cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stdout)
            return result.stdout.strip()

        def git(*args):
            return command('git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                           '-c', 'commit.gpgsign=false', '-c', f'core.hooksPath={os.devnull}', *args)

        def local(*args):
            return command(str(ROOT / 'cupel-tresor'), '--repo', str(self.repo), *args)

        def rows(sql):
            db = sqlite3.connect((self.state / 'local.sqlite3').as_uri() + '?mode=ro', uri=True)
            try:
                return db.execute(sql).fetchall()
            finally:
                db.close()

        for name in ('alpha', 'beta'):
            (self.repo / f'{name}.txt').write_text('original\n')
        git('add', '.')
        git('commit', '-qm', 'Fixture')
        original = git('rev-parse', 'HEAD')
        tasks = [dict(TASK, key='alpha', title='Update alpha', description='Update alpha.\nAcceptance test: alpha matches.',
                      paths=['alpha.txt']),
                 dict(TASK, key='beta', title='Update beta', description='Update beta.\nAcceptance test: beta matches.',
                      paths=['beta.txt'], depends_on=['alpha'])]
        self.proposal(tasks)
        calls = self.root / 'calls'
        calls.mkdir()
        self.binary.write_text(f'#!{sys.executable}\n' + textwrap.dedent(r'''
            import json
            from pathlib import Path
            import subprocess
            import sys

            root = Path(__file__).resolve().parent
            cwd = Path.cwd().resolve()
            prompt = sys.stdin.read()
            assert sys.argv[1:3] == ['--plain', '--trajectory'] and len(sys.argv) == 4
            if 'explicitly assigned local planner' in prompt:
                assert cwd == root / 'repo'
                name = 'plan-' + str(len(list((root / 'calls').glob('plan-*'))) + 1)
                answer = json.loads((root / 'answer.json').read_text())
            else:
                assert 'local implementation worker, not the lead' in prompt
                assert 'Your specialist role is builder.' in prompt
                assert cwd.parent == root / 'repo/.git/tresor-local/worktrees'
                assert subprocess.run(['git', 'symbolic-ref', '-q', 'HEAD']).returncode == 1
                context = json.loads(prompt.splitlines()[-1])
                path, = context['paths']
                name = Path(path).stem
                if name == 'alpha':
                    assert context['prerequisites'] == []
                else:
                    assert name == 'beta'
                    assert Path('alpha.txt').read_text() == 'updated alpha\n'
                    prerequisite, = context['prerequisites']
                    assert prerequisite['result']['evidence'] == 'Updated alpha'
                Path(path).write_text('updated ' + name + '\n')
                check = "from pathlib import Path; assert Path(%r).read_text() == %r" % (path, 'updated ' + name + '\n')
                subprocess.run([sys.executable, '-c', check], check=True)
                outcome = dict(version=1, outcome='completed', evidence='Updated ' + name,
                               checks=['Python content assertion passed'])
                answer = dict(schema_version='ATIF-v1.7', steps=[dict(source='agent', message=json.dumps(outcome))])
            with (root / 'calls' / name).open('x') as record:
                json.dump(dict(cwd=str(cwd), prompt=prompt), record)
            Path(sys.argv[3]).write_text(json.dumps(answer))
            '''))

        def approve(text):
            self.assertIn('Validated proposal', text)
            return re.search(r'Type (APPROVE [0-9a-f]{6})', text)[1].encode() + b'\n'

        def recorded(name):
            return json.loads((calls / name).read_text())

        def review_integrate_accept(name, reference):
            worktree = Path(recorded(name)['cwd'])
            self.assertIn('In Review', local('inspect', reference))
            self.assertEqual((self.repo / f'{name}.txt').read_text(), 'original\n')
            self.assertEqual(command('git', '-C', str(worktree), 'rev-parse', 'HEAD'), git('rev-parse', 'HEAD'))
            patch = command('git', '-C', str(worktree), 'diff', '--binary', 'HEAD', '--') + '\n'
            self.assertIn(f'+updated {name}\n', patch)
            self.assertEqual(command('git', '-C', str(worktree), 'diff', '--name-only'), f'{name}.txt')
            patch_file = self.root / f'{name}.patch'
            patch_file.write_text(patch)
            git('apply', '--check', str(patch_file))
            git('apply', str(patch_file))
            git('add', f'{name}.txt')
            git('commit', '-qm', f'Accept reviewed {name}')
            local('accept', reference)
            self.assertIn('Done', local('inspect', reference))

        self.planning(approve)
        self.assertEqual({path.name for path in calls.iterdir()}, {'plan-1'})
        self.assertEqual(rows('SELECT count(*) FROM local_plan_task'), [(2,)])
        self.assertFalse((self.state / 'worktrees').exists())
        preview = local('preview')
        self.assertIn('LOCAL-1 (priority 2, unblocked)', preview)
        self.assertIn('LOCAL-2: waiting on LOCAL-1', preview)
        run = ('run', '--trust-local', '--turn-limit')
        local(*run, '1')
        self.assertEqual({path.name for path in calls.iterdir()}, {'plan-1', 'alpha'})
        self.assertEqual(git('rev-parse', 'HEAD'), original)
        self.assertEqual(git('status', '--porcelain'), '')
        self.assertIn('LOCAL-2: waiting on LOCAL-1', local('preview'))
        local(*run, '2')  # More budget cannot bypass human acceptance.
        self.assertFalse((calls / 'beta').exists())
        review_integrate_accept('alpha', 'LOCAL-1')
        self.assertIn('LOCAL-2: turn limit', local('preview', '--turn-limit', '1'))
        local(*run, '1')
        self.assertFalse((calls / 'beta').exists())
        self.assertIn('LOCAL-2 (priority 2, unblocked)', local('preview', '--turn-limit', '2'))
        local(*run, '2')
        prerequisite, = json.loads(recorded('beta')['prompt'].splitlines()[-1])['prerequisites']
        issue, revision, identity, outcome = rows(
            'SELECT issue, revision, run, outcome FROM factory_result ORDER BY rowid LIMIT 1')[0]
        self.assertEqual((prerequisite['issue'], prerequisite['revision'], prerequisite['run']),
                         (issue, revision, identity))
        self.assertEqual((revision, outcome), (original, 'completed'))
        self.assertEqual(prerequisite['result'], json.loads((self.state / f'{identity}.txt').read_text()))
        self.assertTrue(prerequisite['comments'])
        review_integrate_accept('beta', 'LOCAL-2')

        before = {table: rows(f'SELECT * FROM {table} ORDER BY rowid') for table in
                  ('local_issue', 'local_plan_task', 'local_comment', 'factory_result', 'factory_budget')}
        self.planning(approve)  # Same approved goal/keys are idempotent through the real CLI.
        self.assertEqual({table: rows(f'SELECT * FROM {table} ORDER BY rowid') for table in before}, before)
        local(*run, '3')  # Spare budget must not duplicate accepted work.
        after = {table: rows(f'SELECT * FROM {table} ORDER BY rowid') for table in before}
        for table in before.keys() - {'local_comment'}:
            self.assertEqual(after[table], before[table], table)
        self.assertEqual(after['local_comment'][:-1], before['local_comment'])
        summary = after['local_comment'][-1][-1]
        self.assertIn('**Milestone outcomes**: Milestone 1: 2/2 done', summary)
        self.assertIn('**Needs review**: none', summary)
        local(*run, '3')  # The updated final summary is also delivered exactly once.
        self.assertEqual({table: rows(f'SELECT * FROM {table} ORDER BY rowid') for table in after}, after)
        self.assertEqual({path.name for path in calls.iterdir()}, {'plan-1', 'plan-2', 'alpha', 'beta'})
        self.assertEqual(rows('SELECT spent FROM factory_budget'), [(2,)])
        self.assertEqual(rows('SELECT count(*) FROM factory_claim'), [(0,)])
        self.assertEqual(len(list((self.state / 'worktrees').iterdir())), 2)
        self.assertEqual(git('status', '--porcelain'), '')
        self.assertTrue((self.root / 'offline-guard-loaded').exists())
        self.assertFalse((self.root / 'network-attempt').exists(), 'Unexpected network/Linear access')
        self.assertFalse((self.root / 'cupel-home').exists())


if __name__ == '__main__':
    unittest.main()
