"""Offline entry-point tests; briefing's implementation is tested by its owner."""

from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from briefing import _checkout
import start


class StartTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        repo = Path(self.directory.name).resolve()
        (repo / '.git').mkdir()
        (repo / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        (repo / '.git' / 'objects').mkdir()
        (repo / '.git' / 'refs').mkdir()
        root = patch('start.ROOT', repo)
        root.start()
        self.addCleanup(root.stop)
        self.output = io.StringIO()
        self.stdout = redirect_stdout(self.output)
        self.stderr = redirect_stderr(self.output)
        self.stdout.__enter__()
        self.stderr.__enter__()
        self.briefing = Mock(return_value=('Read-only briefing', start.ROOT))
        self.module = patch.dict(sys.modules, briefing=SimpleNamespace(
            briefing=self.briefing, _checkout=_checkout))
        self.module.start()

    def tearDown(self):
        self.module.stop()
        self.stderr.__exit__(None, None, None)
        self.stdout.__exit__(None, None, None)

    def terminal(self):
        return patch('start.sys.stdin.isatty', return_value=True)

    def run_guided(self, answers):
        with self.terminal(), patch.object(self.output, 'isatty', return_value=True), \
                patch('builtins.input', side_effect=answers):
            return start.main([])

    def test_eof_and_interrupt_safe_at_menu(self):
        self.assertEqual(self.run_guided([EOFError]), 0)
        self.assertEqual(self.run_guided([KeyboardInterrupt]), 130)

    def test_trust_is_required_before_cupel(self):
        with patch('start.subprocess.Popen') as popen, patch('start.shutil.which') as which:
            self.assertEqual(self.run_guided(['m', 'yes']), 0)
        popen.assert_not_called()
        which.assert_not_called()

    def test_eof_at_trust_never_launches(self):
        with patch('start.subprocess.Popen') as popen:
            self.assertEqual(self.run_guided(['m', EOFError]), 0)
        popen.assert_not_called()

    def test_real_interactive_cupel_inherits_terminal_and_preserves_status(self):
        with patch('start.shutil.which', return_value='/trusted/cupel'), \
                patch('start.subprocess.run', return_value=SimpleNamespace(returncode=7)) as run:
            self.assertEqual(self.run_guided(['m', 'TRUST']), 7)
        self.assertEqual(run.call_args, unittest.mock.call(['/trusted/cupel'], cwd=start.ROOT))
        self.assertIn('default lead', self.output.getvalue())

    def test_missing_cupel_actionable(self):
        with patch('start.shutil.which', return_value=None):
            self.assertEqual(self.run_guided(['m', 'TRUST']), 1)
        self.assertIn('Install/configure Cupel', self.output.getvalue())

    def test_foreign_checkout_is_not_called_magnus(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory).resolve()
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            self.briefing.return_value = ('Foreign checkout', repo)
            with patch('start.shutil.which', return_value='/trusted/cupel'), \
                    patch('start.subprocess.run', return_value=SimpleNamespace(returncode=0)) as run:
                self.assertEqual(self.run_guided(['m', 'TRUST']), 0)
            self.assertEqual(run.call_args, unittest.mock.call(['/trusted/cupel'], cwd=repo))
        self.assertIn('Selected checkout: ' + ascii(str(repo)), self.output.getvalue())
        self.assertNotIn('[m] Start Magnus', self.output.getvalue())
        self.assertIn('not Tresor Magnus', self.output.getvalue())
        self.assertIn(start.PLANNING, self.output.getvalue())

    def test_no_checkout_cannot_start_or_create(self):
        self.briefing.return_value = ('No checkout', None)
        with patch('start.local') as local, patch('start.subprocess.run') as run:
            self.assertEqual(self.run_guided(['m']), 1)
            self.assertEqual(self.run_guided(['t']), 1)
            self.assertEqual(self.run_guided(['f']), 1)
        local.assert_not_called()
        run.assert_not_called()
        self.assertIn('offline demo', self.output.getvalue())

    def test_task_preview_then_confirmation_then_creation_and_queue_preview(self):
        answers = iter(['t', 'Test parser', 'src/main.rs'])

        def answer(prompt):
            if 'CREATE' not in prompt:
                return next(answers)
            self.assertIn('Command:', self.output.getvalue())
            self.assertIn('existing watcher', self.output.getvalue())
            self.assertIn('not a dry run', self.output.getvalue())
            self.assertIn('Selected checkout: ' + ascii(str(start.ROOT)), self.output.getvalue())
            return 'CREATE'

        with self.terminal(), patch.object(self.output, 'isatty', return_value=True), \
                patch('builtins.input', side_effect=answer), \
                patch('start.local', return_value=0) as local:
            self.assertEqual(start.main([]), 0)
        self.assertEqual(local.call_args_list, [
            unittest.mock.call(start.ROOT, ['add', '--path=src/main.rs', '--', 'Test parser']),
            unittest.mock.call(start.ROOT, ['preview'])])
        self.assertNotIn('not dispatched', self.output.getvalue())
        self.assertIn('may already be running', self.output.getvalue())

    def test_cancel_or_eof_at_create_never_writes(self):
        for answer in ('yes', EOFError):
            with self.subTest(answer=answer), patch('start.local') as local, \
                    patch('start.subprocess.Popen') as popen:
                self.assertEqual(self.run_guided(['t', 'Test parser', 'src/main.rs', answer]), 0)
                local.assert_not_called()
                popen.assert_not_called()

    def test_invalid_task_scopes_never_write(self):
        for path in ('', '.', '..', '../secret', '/absolute', '.git/config', 'a/../b', 'a//b', '\x1b[2J'):
            with self.subTest(path=path), patch('start.local') as local:
                self.assertEqual(self.run_guided(['t', 'Test parser', path]), 1)
                local.assert_not_called()

    def test_failed_add_does_not_preview_or_dispatch(self):
        with patch('start.local', return_value=1) as local:
            self.assertEqual(self.run_guided(['t', 'Test parser', 'src/main.rs', 'CREATE']), 1)
        self.assertEqual(local.call_count, 1)

    def test_demo_and_floor_are_explicit(self):
        with patch('start.command', return_value=0) as command:
            self.assertEqual(self.run_guided(['d']), 0)
        command.assert_called_once_with('demo', start.ROOT, [])
        with patch('start.local', return_value=0) as local:
            self.assertEqual(self.run_guided(['f']), 0)
        local.assert_called_once_with(start.ROOT, ['tui'])

    def test_help_does_not_import_briefing(self):
        with self.assertRaises(SystemExit) as error:
            start.main(['--help'])
        self.assertEqual(error.exception.code, 0)
        self.briefing.assert_not_called()

    def test_prerequisite_failure_hides_private_exception(self):
        self.briefing.side_effect = OSError('private-value')
        self.assertEqual(start.main([]), 1)
        self.assertNotIn('private-value', self.output.getvalue())

    def test_invalid_checkout_cannot_reach_trust_or_create(self):
        with tempfile.TemporaryDirectory() as directory, patch('builtins.input') as prompt:
            self.assertEqual(start.start_session(Path(directory)), 1)
            self.assertEqual(start.first_task(Path(directory)), 1)
        prompt.assert_not_called()

    def test_changed_checkout_cannot_reach_trust_or_create(self):
        nested = start.ROOT / 'nested'
        nested.mkdir()
        with patch('builtins.input') as prompt, patch('start.subprocess.Popen') as popen:
            self.assertEqual(start.start_session(nested), 1)
            self.assertEqual(start.first_task(nested), 1)
        prompt.assert_not_called()
        popen.assert_not_called()

    def test_head_only_checkout_cannot_reach_trust_or_create(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / '.git').mkdir()
            (repo / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
            with patch('builtins.input') as prompt, patch('start.subprocess.Popen') as popen:
                self.assertEqual(start.start_session(repo), 1)
                self.assertEqual(start.first_task(repo), 1)
            prompt.assert_not_called()
            popen.assert_not_called()

    def test_identity_and_title_cannot_print_terminal_controls(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / 'repo\x1b[2J'
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            self.briefing.return_value = ('Read-only briefing', repo)
            self.assertEqual(self.run_guided(['m', '']), 0)
            self.assertIn(ascii(str(repo.resolve())), self.output.getvalue())
            with patch('start.local') as local:
                self.assertEqual(self.run_guided(['t', 'title\x1b[2J']), 1)
                local.assert_not_called()
        self.assertNotIn('\x1b', self.output.getvalue())


class ExecutableTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Path(self.directory.name).resolve() / 'checkout'
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        self.link = Path(self.directory.name) / 'cupel-tresor'
        self.link.symlink_to(start.ROOT / 'cupel-tresor')

    def execute(self, *args, cwd=None):
        return subprocess.run([str(self.link), *args], cwd=cwd or self.repo,
                              input='', capture_output=True, text=True, timeout=10)

    def executable(self, path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'#!{sys.executable}\n{body}\n')
        path.chmod(0o755)

    def test_real_cancellation_never_executes_relative_path_git(self):
        marker = self.repo / 'git-executed'
        self.executable(self.repo / 'bin' / 'git',
                        f'from pathlib import Path\nPath({str(marker)!r}).touch()\n'
                        f'print({str(self.repo)!r})')
        with chdir(self.repo), patch.dict(os.environ, PATH='bin'), \
                redirect_stdout(io.StringIO()):
            for action, answers in ((start.start_session, ['']),
                                    (start.start_session, [EOFError]),
                                    (start.first_task, ['Task', 'src', '']),
                                    (start.first_task, ['Task', 'src', EOFError])):
                with self.subTest(action=action.__name__, answers=answers), \
                        patch('builtins.input', side_effect=answers):
                    marker.unlink(missing_ok=True)
                    try:
                        self.assertEqual(action(self.repo), 0)
                    except EOFError:
                        pass  # main handles EOF; neither direct action may execute Git.
                    self.assertFalse(marker.exists(), 'Git ran before explicit confirmation')

    def test_confirmation_pins_cupel_selected_from_relative_path(self):
        caller = Path(self.directory.name) / 'caller'
        selected = self.repo / 'selected-cupel'
        wrong = self.repo / 'wrong-cupel'
        self.executable(caller / 'bin' / 'cupel',
                        f'from pathlib import Path\nPath({str(selected)!r}).write_text(str(Path.cwd()))')
        self.executable(self.repo / 'bin' / 'cupel',
                        f'from pathlib import Path\nPath({str(wrong)!r}).touch()')
        with chdir(caller), patch.dict(os.environ, PATH='bin' + os.pathsep + os.defpath), \
                patch('builtins.input', return_value='TRUST'), redirect_stdout(io.StringIO()):
            self.assertEqual(start.start_session(self.repo), 0)
        self.assertTrue(selected.exists(), 'The originally selected Cupel did not run')
        self.assertEqual(selected.read_text(), str(self.repo))
        self.assertFalse(wrong.exists())

    def test_real_help_and_local_help_use_public_name(self):
        for arguments in (('--help',), ('add', '--help'), ('watch', '--help')):
            with self.subTest(arguments=arguments):
                result = self.execute(*arguments)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('usage: cupel-tresor', result.stdout)
                self.assertNotIn('.py', result.stdout)

    def test_real_parser_preserves_worker_authorization(self):
        for command in ('run', 'watch'):
            for arguments in ([], ['--turn-limit', '1'], ['--trust-local']):
                with self.subTest(command=command, arguments=arguments):
                    result = self.execute(command, *arguments)
                    self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse((self.repo / '.git' / 'tresor-local').exists())

    def test_guided_flag_like_input_reaches_real_local_parser_as_data(self):
        with patch('builtins.input', side_effect=['--help', '--scope', 'CREATE']), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(start.first_task(self.repo), 0, output.getvalue())
        self.assertIn('Task created.', output.getvalue())
        self.assertTrue((self.repo / '.git' / 'tresor-local').exists())

    def test_nonterminal_and_explicit_briefing_are_read_only(self):
        for arguments in ((), ('briefing',), ('--repo', str(self.repo), 'briefing')):
            with self.subTest(arguments=arguments):
                result = self.execute(*arguments)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(result.stdout)
                self.assertNotIn('Choose:', result.stdout)
        self.assertFalse((self.repo / '.git' / 'tresor-local').exists())
        self.assertEqual(self.execute('status').returncode, 0)

    @unittest.skipUnless(os.name == 'posix', 'PTY requires Unix')
    def test_guided_create_with_flag_like_input_in_real_terminal(self):
        import errno
        import pty
        import select

        master, slave = pty.openpty()
        process = subprocess.Popen([str(self.link)], cwd=self.repo,
                                   stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        output = bytearray()
        try:
            os.write(master, b't\n--help\n--scope\nCREATE\n')
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError as error:
                        if error.errno != errno.EIO:
                            raise
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
                elif process.poll() is not None:
                    break
            process.wait(timeout=1)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            os.close(master)
        text = output.decode(errors='replace')
        self.assertEqual(process.returncode, 0, text)
        self.assertIn('Cupel Tresor', text)
        self.assertIn('Selected checkout: ' + ascii(str(self.repo)), text)
        self.assertLess(text.index('existing watcher'), text.index('Type CREATE'))
        self.assertIn('not a dry run', text)
        self.assertIn('Task created.', text)
        status = self.execute('status')
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn('Todo', status.stdout)
        clean = subprocess.run(['git', 'status', '--porcelain'], cwd=self.repo,
                               capture_output=True, text=True, check=True)
        self.assertEqual(clean.stdout, '')


if __name__ == '__main__':
    unittest.main()
