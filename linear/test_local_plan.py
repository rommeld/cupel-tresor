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
                self.assertFalse(self.state.exists(), 'Queue state was written before approval')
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


if __name__ == '__main__':
    unittest.main()
