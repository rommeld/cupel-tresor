"""Offline entry-point tests; briefing's implementation is tested by its owner."""

from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import start


class StartTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        self.stdout = redirect_stdout(self.output)
        self.stderr = redirect_stderr(self.output)
        self.stdout.__enter__()
        self.stderr.__enter__()
        self.briefing = Mock(return_value=('Read-only briefing', start.ROOT))
        self.module = patch.dict(sys.modules, briefing=SimpleNamespace(briefing=self.briefing))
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

    def test_nonterminal_briefing_never_prompts_or_imports_local(self):
        with patch('start.sys.stdin.isatty', return_value=False), \
                patch('builtins.input') as prompt, patch('start.local') as local:
            self.assertEqual(start.main([]), 0)
        prompt.assert_not_called()
        local.assert_not_called()
        self.assertIn('Read-only briefing', self.output.getvalue())
        self.briefing.assert_called_once_with(Path.cwd())

    def test_redirected_stdout_never_prompts(self):
        with self.terminal(), patch('builtins.input') as prompt:
            self.assertEqual(start.main([]), 0)
        prompt.assert_not_called()

    def test_explicit_briefing_no_menu_and_repo_path(self):
        with patch('builtins.input') as prompt:
            self.assertEqual(start.main(['--repo', '/example', 'briefing']), 0)
        self.briefing.assert_called_once_with(Path('/example'))
        prompt.assert_not_called()

    def test_default_quit_has_no_side_effects(self):
        with patch('start.local') as local, patch('start.subprocess.run') as run:
            self.assertEqual(self.run_guided(['']), 0)
        local.assert_not_called()
        run.assert_not_called()

    def test_eof_and_interrupt_safe_at_menu(self):
        self.assertEqual(self.run_guided([EOFError]), 0)
        self.assertEqual(self.run_guided([KeyboardInterrupt]), 130)

    def test_trust_is_required_before_cupel(self):
        with patch('start.subprocess.run') as run, patch('start.shutil.which') as which:
            self.assertEqual(self.run_guided(['m', 'yes']), 0)
        run.assert_not_called()
        which.assert_not_called()

    def test_eof_at_trust_never_launches(self):
        with patch('start.subprocess.run') as run:
            self.assertEqual(self.run_guided(['m', EOFError]), 0)
        run.assert_not_called()

    def test_real_interactive_cupel_inherits_terminal_and_preserves_status(self):
        with patch('start.shutil.which', return_value='/trusted/cupel'), \
                patch('start.subprocess.run', return_value=SimpleNamespace(returncode=7)) as run:
            self.assertEqual(self.run_guided(['m', 'TRUST']), 7)
        run.assert_called_once_with(['/trusted/cupel'], cwd=start.ROOT)
        self.assertIn('default lead', self.output.getvalue())

    def test_missing_cupel_actionable(self):
        with patch('start.shutil.which', return_value=None):
            self.assertEqual(self.run_guided(['m', 'TRUST']), 1)
        self.assertIn('Install/configure Cupel', self.output.getvalue())

    def test_foreign_checkout_is_not_called_magnus(self):
        self.briefing.return_value = ('Foreign checkout', Path('/foreign'))
        with patch('start.shutil.which', return_value='/trusted/cupel'), \
                patch('start.subprocess.run', return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(self.run_guided(['m', 'TRUST']), 0)
        run.assert_called_once_with(['/trusted/cupel'], cwd=Path('/foreign'))
        self.assertIn('not Tresor Magnus', self.output.getvalue())
        self.assertIn(start.PLANNING, self.output.getvalue())

    def test_no_checkout_cannot_start_or_create(self):
        self.briefing.return_value = ('No checkout', None)
        with patch('start.local') as local, patch('start.subprocess.run') as run:
            self.assertEqual(self.run_guided(['m']), 1)
            self.assertEqual(self.run_guided(['t']), 1)
        local.assert_not_called()
        run.assert_not_called()

    def test_task_preview_then_confirmation_then_creation_and_queue_preview(self):
        answers = iter(['t', 'Test parser', 'src/main.rs'])

        def answer(prompt):
            if 'CREATE' not in prompt:
                return next(answers)
            self.assertIn('Preview:', self.output.getvalue())
            return 'CREATE'

        with self.terminal(), patch.object(self.output, 'isatty', return_value=True), \
                patch('builtins.input', side_effect=answer), \
                patch('start.local', return_value=0) as local:
            self.assertEqual(start.main([]), 0)
        self.assertEqual(local.call_args_list, [
            unittest.mock.call(start.ROOT, ['add', 'Test parser', '--path', 'src/main.rs']),
            unittest.mock.call(start.ROOT, ['preview'])])
        self.assertIn('not dispatched', self.output.getvalue())

    def test_cancel_or_eof_at_create_never_writes(self):
        for answer in ('yes', EOFError):
            with self.subTest(answer=answer), patch('start.local') as local:
                self.assertEqual(self.run_guided(['t', 'Test parser', 'src/main.rs', answer]), 0)
                local.assert_not_called()

    def test_invalid_task_scopes_never_write(self):
        for path in ('', '.', '..', '../secret', '/absolute', '.git/config', 'a/../b', 'a//b'):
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

    def test_existing_commands_preserve_arguments_and_status_without_briefing(self):
        for verb in (*start.LOCAL, 'tui'):
            with self.subTest(verb=verb), patch('start.local', return_value=9) as local:
                self.assertEqual(start.main(['--repo', '/example', verb, '--help']), 9)
                local.assert_called_once_with(Path('/example'), [verb, '--help'])
        self.briefing.assert_not_called()

    def test_actual_local_parser_still_requires_trust_and_turn_limit(self):
        for verb in ('run', 'watch'):
            for arguments in ([], ['--turn-limit', '1'], ['--trust-local']):
                with self.subTest(verb=verb, arguments=arguments), \
                        patch('local.operate') as operate, self.assertRaises(SystemExit) as error:
                    start.main([verb, *arguments])
                self.assertEqual(error.exception.code, 2)
                operate.assert_not_called()

    def test_help_does_not_import_briefing(self):
        with self.assertRaises(SystemExit) as error:
            start.main(['--help'])
        self.assertEqual(error.exception.code, 0)
        self.briefing.assert_not_called()

    def test_prerequisite_failure_hides_private_exception(self):
        self.briefing.side_effect = OSError('private-value')
        self.assertEqual(start.main([]), 1)
        self.assertNotIn('private-value', self.output.getvalue())

    def test_symlink_entry_from_foreign_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            link = Path(directory) / 'cupel-tresor'
            link.symlink_to(start.ROOT / 'cupel-tresor')
            result = subprocess.run([str(link), '--help'], cwd=directory,
                                    capture_output=True, text=True, env=dict(os.environ))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('guided local Tresor', result.stdout)


if __name__ == '__main__':
    unittest.main()
