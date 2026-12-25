"""Offline coverage for the local status dashboard."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import local


class LocalDashboardTest(unittest.TestCase):
    def setUp(self):
        clock = self.enterContext(patch.object(local, 'time', wraps=local.time))
        clock.time.return_value = 1000
        self.cards = {
            'goal': dict(id='goal', identifier='LOCAL-0', state='Todo'),
            'first': dict(id='first', identifier='LOCAL-2', state='In Progress',
                          title='private-title', comments=['private-handoff cost secret']),
            'second': dict(id='second', identifier='LOCAL-10', state='Todo',
                           title='private-title', paths=['/private/path']),
        }
        self.shift = SimpleNamespace(
            board=Mock(), claims=Mock(), pause=Mock(), discover=Mock(), latest=Mock(return_value=None),
            scopes={'second': ['private-path'], 'first': ['private-path']})
        self.shift.board.read.return_value = self.cards
        self.shift.claims.active.return_value = [
            dict(issue='first', worker='/private/worker\nsecret', run='private-run', expires=1001),
            dict(issue='goal', worker='private-lead', run='private-lead-run', expires=1001)]
        self.shift.pause.exists.return_value = False

    def output(self):
        output = StringIO()
        with redirect_stdout(output):
            local.dashboard(self.shift)
        return output.getvalue()

    def test_counts_labels_order_and_privacy(self):
        output = self.output()
        self.assertEqual(output,
                         'Not paused\nBacklog: 0 | Canceled: 0 | Done: 0 | Duplicate: 0 | '
                         'In Progress: 1 | In Review: 0 | Todo: 1\n'
                         'LOCAL-2 In Progress Worker-1\nLOCAL-10 Todo -\n')
        self.shift.discover.assert_called_once_with(self.cards)
        self.shift.latest.assert_not_called()
        for value in ('private', 'secret', 'cost', 'handoff', 'LOCAL-0', 'first', 'second'):
            self.assertNotIn(value, output)

    def test_empty_paused_board(self):
        self.shift.scopes = {}
        self.shift.pause.exists.return_value = True
        output = self.output()
        self.assertTrue(output.startswith('Paused\n'))
        self.assertIn('Todo: 0', output)
        self.assertNotIn('LOCAL-', output)
        self.assertNotIn('Worker-', output)

    def test_generated_worker_labels(self):
        self.shift.claims.active.return_value.append(
            dict(issue='second', worker='another-private-worker', run='another-private-run', expires=1001))
        self.assertIn('LOCAL-10 Todo Worker-2\n', self.output())
        self.shift.claims.active.return_value[-1]['worker'] = '/private/worker\nsecret'
        self.assertIn('LOCAL-10 Todo Worker-1\n', self.output())

    def test_expired_claims_do_not_get_worker_labels(self):
        claims = self.shift.claims.active.return_value
        claims[0]['expires'] = 1000
        claims.append(dict(issue='second', worker='other', run='other-run', expires=1001))
        self.assertEqual(self.output().splitlines()[-2:],
                         ['LOCAL-2 In Progress Stale', 'LOCAL-10 Todo Worker-1'])

    def test_refresh_reads_new_state_and_waits_five_seconds_without_sleeping(self):
        def refresh(seconds):
            self.assertEqual(seconds, 5)
            if self.shift.board.read.call_count == 2:
                raise KeyboardInterrupt
            self.cards['first']['state'] = 'Done'
            self.shift.claims.active.return_value = []

        output = StringIO()
        with redirect_stdout(output), patch.object(local.time, 'sleep', side_effect=refresh) as sleep:
            with self.assertRaises(KeyboardInterrupt):
                local.watch_status(self.shift)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(self.shift.board.read.call_count, 2)
        self.assertEqual(self.shift.claims.active.call_count, 2)
        self.assertIn('LOCAL-2 In Progress Worker-1', output.getvalue())
        self.assertIn('LOCAL-2 Done -', output.getvalue())

    def invoke(self, *args):
        output = StringIO()
        with redirect_stdout(output), patch.object(local.os, 'umask'), \
                patch.object(local, 'checkout', return_value=(Path('repo'), Path('common'))), \
                patch.object(local, 'private_root', return_value=Path('state')), \
                patch.object(local, 'Store'), patch('local_board.LocalBoard'), \
                patch.object(local, 'Claims'), patch.object(local, 'LocalShift', return_value=self.shift):
            code = local.main(list(args))
        return code, output.getvalue()

    def test_status_watch_cli_and_ctrl_c(self):
        with patch.object(local.time, 'sleep', side_effect=KeyboardInterrupt) as sleep, \
                patch.object(local, 'status') as status:
            code, output = self.invoke('status', '--watch')
        self.assertEqual(code, 130)
        sleep.assert_called_once_with(5)
        status.assert_not_called()
        self.assertIn('LOCAL-2 In Progress Worker-1', output)
        self.assertIn('Stopped.', output)

    def test_normal_status_and_inspect_dispatch_unchanged(self):
        self.shift.claims.active.return_value = []
        with patch.object(local, 'watch_status') as watch:
            code, output = self.invoke('status')
        self.assertEqual(code, 0)
        self.assertEqual(output, 'Not paused\nLOCAL-10 second Todo\nLOCAL-2 first In Progress\n')
        watch.assert_not_called()
        with patch.object(local, 'inspect') as inspect:
            code, output = self.invoke('inspect', 'LOCAL-2')
        self.assertEqual((code, output), (0, ''))
        inspect.assert_called_once_with(self.shift, 'LOCAL-2')


if __name__ == '__main__':
    unittest.main()
