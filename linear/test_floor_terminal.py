"""Offline terminal smoke tests for the local factory floor."""

from contextlib import closing, contextmanager
import errno
import os
from pathlib import Path
import re
import select
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

if os.name == 'posix':
    import pty
    import termios


CLI = Path(__file__).with_name('local.py').resolve()
PRIVATE = 'Fixture private task description'
ANSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]')
GUARD_STATE = '''
import os, runpy, sys

def check(path):
    if not isinstance(path, int) and 'tresor-local' in os.fsdecode(path):
        raise RuntimeError('Demo accessed local state')

def guard(event, args):
    if event in ('open', 'sqlite3.connect') and isinstance(args[0], (bytes, str)):
        check(args[0])

def checked(operation):
    def call(path, *args, **kwargs):
        check(path)
        return operation(path, *args, **kwargs)
    return call

sys.addaudithook(guard)
os.stat, os.lstat = checked(os.stat), checked(os.lstat)
sys.argv.pop(0)
sys.path.insert(0, os.path.dirname(sys.argv[0]))
runpy.run_path(sys.argv[0], run_name='__main__')
'''


@unittest.skipUnless(os.name == 'posix', 'Unix terminal required')
class FloorTerminalTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.repo / '.git' / 'tresor-local'
        bin_dir = self.repo / 'bin'
        bin_dir.mkdir()
        for name in ('cupel', 'cupel-acp', 'docker'):
            trap = bin_dir / name
            trap.write_text('#!/bin/sh\n: > "$HOME/worker-called"\nexit 1\n')
            trap.chmod(0o700)
        self.env = dict(PATH=f'{bin_dir}{os.pathsep}{os.defpath}', HOME=str(self.repo),
                        CUPEL_HOME=str(self.repo / 'cupel-home'), TERM='xterm', LC_ALL='C',
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, PYTHONDONTWRITEBYTECODE='1')
        self.command('git', 'init', '-q')
        self.command(*self.cli('add', PRIVATE, '--path', 'README.md'))

    def cli(self, *args):
        return (sys.executable, str(CLI), '--repo', str(self.repo), *args)

    def command(self, *args):
        result = subprocess.run(args, cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=5)
        self.assertEqual(result.returncode, 0, result.stdout)
        return result

    def queue(self):
        uri = (self.state / 'local.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            return list(db.iterdump())

    def assert_idle(self, before):
        self.assertEqual(self.queue(), before)
        self.assertFalse((self.repo / 'worker-called').exists())
        self.assertFalse(list((self.state / 'worktrees').glob('*')))

    @contextmanager
    def terminal(self, *args, guard_state=False, private=()):
        try:
            master, slave = pty.openpty()
        except OSError as error:
            if error.errno in (errno.ENOENT, errno.ENODEV, errno.ENOSYS, errno.EPERM, errno.EACCES):
                self.skipTest('PTY unavailable')
            raise
        try:
            termios.tcsetwinsize(slave, (32, 100))
            settings = termios.tcgetattr(slave)
            output = bytearray()
            cursor = 0
            command = self.cli('tui', *args)
            if guard_state:
                command = (command[0], '-c', GUARD_STATE, *command[1:])
            with subprocess.Popen(command, cwd=self.repo, env=self.env,
                                  stdin=slave, stdout=slave, stderr=slave) as child:
                def read_until(pattern):
                    nonlocal cursor
                    deadline = time.monotonic() + 5
                    while True:
                        plain = ANSI.sub(b'', output)
                        if match := re.search(pattern, plain[cursor:]):
                            cursor += match.end()
                            return
                        left = deadline - time.monotonic()
                        if left <= 0 or not select.select([master], [], [], left if child.poll() is None else 0)[0]:
                            self.fail(f'Missing terminal output {pattern!r}; CLI exit: {child.poll()}')
                        output.extend(os.read(master, 8192))

                try:
                    yield read_until, lambda keys: os.write(master, keys)
                    deadline = time.monotonic() + 5
                    while child.poll() is None:
                        left = deadline - time.monotonic()
                        self.assertGreater(left, 0, 'Terminal did not exit after q')
                        if select.select([master], [], [], min(left, 0.1))[0]:
                            output.extend(os.read(master, 8192))
                    self.assertEqual(child.returncode, 0)
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=5)
                while select.select([master], [], [], 0)[0]:
                    output.extend(os.read(master, 8192))
            restored = termios.tcgetattr(slave)
            for attrs in (settings, restored):
                attrs[3] &= ~getattr(termios, 'PENDIN', 0)
            self.assertEqual(restored, settings)
            self.assertTrue(output.isascii())
            self.assertNotIn(PRIVATE.encode(), ANSI.sub(b'', output))
            for value in private:
                self.assertNotIn(value, ANSI.sub(b'', output))
        finally:
            os.close(slave)
            os.close(master)

    def test_terminal_confirms_pause_and_resume(self):
        before = self.queue()
        with self.terminal() as (until, key):
            until(rb'CUPEL TRESOR')
            until(rb'LOCAL-1')
            key(b'p')
            until(rb'Pause watch.*y confirms')
            self.assertFalse(list(self.state.glob('*.paused')))
            key(b'y')
            until(rb'Watch paused')
            marker, = self.state.glob('*.paused')
            key(b'p')
            until(rb'Resume watch.*y confirms')
            self.assertTrue(marker.exists())
            key(b'y')
            until(rb'Watch resumed')
            self.assertFalse(marker.exists())
            key(b'q')
        self.assert_idle(before)

    def test_terminal_toggles_demo_without_queue_actions(self):
        before = self.queue()
        with self.terminal() as (until, key):
            until(rb'CUPEL TRESOR')
            until(rb'LOCAL-1')
            key(b'd')
            until(rb'\bDEMO\b')
            key(b'p')
            until(rb'Pause control unavailable')
            key(b'yd')
            until(rb'\bLOCAL\b(?!-)')
            key(b'q')
        self.assertFalse(list(self.state.glob('*.paused')))
        self.assert_idle(before)

    def test_terminal_demo_starts_without_opening_state(self):
        before = self.queue()
        with self.terminal('--demo', guard_state=True) as (until, key):
            until(rb'CUPEL TRESOR')
            until(rb'\bDEMO\b')
            key(b'q')
        self.assert_idle(before)

    def test_terminal_crew_reads_only_local_and_renders_normalized_refresh(self):
        before = self.queue()
        block = 'block:00000000-0000-0000-0000-000000000001'
        label = 'Ada-fixture-raw-label'
        metadata = 'Fixture raw Rex metadata'
        identity = 'fixture-private-turn'
        rex = self.repo / 'bin' / 'rex'
        rex.write_text(f'''#!/bin/sh
: > "$HOME/rex-called"
case "$*" in
  '--autostart=false --timeout 400ms block ls --short=false --json')
    printf '%s\\n' '{{"blocks":[{{"block_id":"{block}","label":"{label}"}}]}}' ;;
  '--autostart=false --timeout 400ms block call -b {block} program_status')
    state=working
    [ ! -f "$HOME/rex-waiting" ] || state=blocked
    stamp=$(date -u '+%Y-%m-%dT%H:%M:%SZ')
    printf '{{"records":[{{"id":"{identity}","app":"cupel","effective_app":"cupel","state":"%s",' "$state"
    printf '"updated_at":"%s","owner":{{"pid":123}},"msg":"{metadata}"}}]}}\\n' "$stamp" ;;
  *) exit 1 ;;
esac
''')
        rex.chmod(0o700)
        forbidden = tuple(value.encode() for value in (block, label, metadata, identity))
        with self.terminal('--demo', '--crew', guard_state=True, private=forbidden) as (until, key):
            until(rb'DEMO CREW / SIMULATED')
            key(b'q')
        self.assertFalse((self.repo / 'rex-called').exists())

        with self.terminal('--crew', private=forbidden) as (until, key):
            until(rb'REX CREW / LIVE')
            until(rb'\bAda\b')
            until(rb'\bWORK\b')
            (self.repo / 'rex-waiting').touch()
            until(rb'\bWAITING\b')
            key(b'q')
        self.assertTrue((self.repo / 'rex-called').exists())
        self.assert_idle(before)

    def test_non_tty_stays_read_only(self):
        before = self.queue()
        for args, label in (((), b'LOCAL-1'), (('--demo',), b'DEMO')):
            result = self.command(*self.cli('tui', *args))
            self.assertIn(label, result.stdout)
            self.assertTrue(result.stdout.isascii())
            self.assertNotIn(PRIVATE.encode(), result.stdout)
        self.assert_idle(before)
