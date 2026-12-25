from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import local


class LocalAlertTest(unittest.TestCase):
    def test_watch_reports_each_episode_once_without_private_details(self):
        scans = iter([None, None, {'blocked', 'recovery'}, {'blocked', 'recovery'}, set(), None])
        delays = []
        watch = local.LocalShift.watch

        async def run(shift):
            shift.reasons = next(scans)
            if shift.reasons is None:
                raise local.WorkerError('private dispatch detail')

        async def watch_without_delay(shift, stop):
            async def tick(delay):
                delays.append(delay)
                if len(delays) == 6:
                    stop.set()

            await watch(shift, stop, sleep=tick)

        root = Path('.')
        modules = {
            'local_board': SimpleNamespace(LocalBoard=lambda *_: SimpleNamespace(goal='fixture-goal')),
            'local_runner': SimpleNamespace(LocalRunner=lambda *_: SimpleNamespace(repos={}, revision=None)),
        }
        store = SimpleNamespace(save=lambda *_: None)
        with (patch.dict('sys.modules', modules),
              patch.multiple(local, checkout=lambda _: (root, root), private_root=lambda _: root,
                             Store=lambda _: store, Claims=lambda store, project: SimpleNamespace(
                                 store=store, project=project)),
              patch.object(local.LocalShift, 'run', run),
              patch.object(local.LocalShift, 'watch', watch_without_delay),
              redirect_stdout(StringIO()), redirect_stderr(StringIO()) as stderr):
            local.operate(SimpleNamespace(repo=root, command='watch', turn_limit=1))

        self.assertEqual(delays, [30, 60, 15, 15, 15, 30])
        self.assertEqual(stderr.getvalue().splitlines(), [
            'Local watch: Factory is offline.',
            'Local watch: Work is blocked.',
            'Local watch: Recovery needs attention.',
            'Local watch: Factory is offline.',
        ])
