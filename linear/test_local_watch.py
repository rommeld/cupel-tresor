from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
import unittest
from unittest.mock import patch

import local
import test_local


class LocalWatchTest(unittest.TestCase):
    setUp = test_local.LocalTest.setUp
    command = test_local.LocalTest.command
    git = test_local.LocalTest.git
    local = test_local.LocalTest.local

    def test_watch_discovers_new_task_and_resumes_after_paused_ticks(self):
        watch = local.LocalShift.watch
        delays = []
        head = self.git('rev-parse', 'HEAD')

        async def controlled_watch(shift, stop):
            async def tick(delay):
                delays.append(delay)
                self.assertEqual(delay, 15)
                if len(delays) == 1:
                    self.assertEqual(shift.scopes, {})
                    self.assertEqual(list(self.calls.iterdir()), [])
                    self.local('add', 'Fixture Gamma', '--path', 'gamma.txt')
                    self.local('pause')
                    self.assertTrue(shift.pause.exists())
                elif len(delays) in (2, 3):
                    self.assertTrue(shift.pause.exists())
                    self.assertEqual(list(self.calls.iterdir()), [])
                    self.assertEqual(shift.claims.spent(), 0)
                    status = self.local('status').stdout
                    self.assertTrue(status.startswith('Paused\n'), status)
                    self.assertRegex(status, r'(?m)^LOCAL-1\b[^\n]*\bTodo\b')
                    if len(delays) == 3:
                        self.local('resume')
                        self.assertFalse(shift.pause.exists())
                else:
                    marker, = self.calls.iterdir()
                    self.assertEqual(marker.read_text(), 'gamma')
                    self.assertEqual(list(shift.scopes.values()), [['gamma.txt']])
                    self.assertEqual(shift.claims.spent(), 1)
                    status = self.local('status').stdout
                    self.assertTrue(status.startswith('Not paused\n'), status)
                    self.assertRegex(status, r'(?m)^LOCAL-1\b[^\n]*\bIn Review\b')
                    self.assertEqual((self.state / 'worktrees' / marker.name / 'gamma.txt').read_text(),
                                     'updated gamma\n')
                    stop.set()

            await watch(shift, stop, sleep=tick)

        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        with (patch.dict(os.environ, self.env, clear=True),
              patch.object(local.LocalShift, 'watch', controlled_watch),
              redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr):
            result = local.main(['--repo', str(self.repo), 'watch', '--trust-local', '--turn-limit', '1'])

        self.assertEqual(result, 0)
        self.assertIn('Watching local tasks.', stdout.getvalue())
        self.assertEqual(stderr.getvalue(), '')
        self.assertEqual(delays, [15, 15, 15, 15])
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('status', '--porcelain', '--untracked-files=all'), '')
