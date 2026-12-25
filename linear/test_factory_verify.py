"""Offline verification tests using real Git snapshots and a fake Docker client."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from demo import DemoBoard
from factory import Shift
from factory_claims import Claims
from factory_verify import load, verify
from linear_agent import Store
from linear_agent_worker import ReviewResult, WorkerError
import test_factory_publish as publication


FAKE = '''
import os
from pathlib import Path
import sys
import time

args = sys.argv[1:]
log = Path(__file__).with_name('docker.log')
if args[:2] == ['rm', '-f']:
    with log.open('a') as f:
        f.write('cleanup\\n')
    sys.exit(0)
assert args[0] == 'run'
assert {'--pull=never', '--network=none', '--user=65534:65534', '--read-only',
        '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pids-limit=64',
        '--memory=768m', '--cpus=1', '--log-driver=none'} <= set(args)
assert 'PYTHONDONTWRITEBYTECODE' not in os.environ
assert args.count('--env') == 1 and args[args.index('--env') + 1] == 'HOME=/tmp'
assert args.count('--mount') == 1
mount = args[args.index('--mount') + 1]
assert mount.endswith(',dst=/repo,readonly')
checkout = Path(mount.removeprefix('type=bind,src=').split(',')[0])
assert checkout.stat().st_mode & 0o005 == 0o005
assert (checkout / 'new').stat().st_mode & 0o005 == 0o005
assert (checkout / 'tool').read_bytes() == b'updated\\xff'
assert (checkout / 'tool').stat().st_mode & 0o777 == 0o755
assert not (checkout / 'obsolete').exists()
assert (checkout / 'new' / 'file').read_bytes() == b'\\0binary'
assert (checkout / 'new' / 'file').stat().st_mode & 0o777 == 0o644
assert (checkout / 'keep').read_bytes() == b'original'
assert not (checkout / '.git').exists()
entry = args.index('--entrypoint')
command, image, *rest = args[entry + 1:]
assert image == 'sha256:' + 'a' * 64
with log.open('a') as f:
    f.write(command + '\\n')
if command == 'wait':
    time.sleep(60)
elif command == 'retry' and log.read_text().count('retry') == 1:
    sys.exit(17)
elif command == 'fail':
    sys.exit(17)
elif command == 'infra':
    sys.exit(125)
else:
    assert rest == ['synthetic argument; not a shell command']
'''


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = self.root / 'source'
        source.mkdir()
        for name in ('tool', 'obsolete', 'keep'):
            (source / name).write_bytes(b'original')
        git = ['git', '-C', str(source), '-c', 'user.name=Fixture',
               '-c', 'user.email=fixture@example.invalid', '-c', 'commit.gpgsign=false',
               '-c', f'core.hooksPath={os.devnull}']
        for args in (['init'], ['add', '.'], ['commit', '-m', 'Fixture']):
            subprocess.run(git + args, check=True, capture_output=True)
        self.revision = subprocess.check_output(git + ['rev-parse', 'HEAD']).decode().strip()
        self.repo = {'mirror': source / '.git'}
        self.changes = [('new/file', '100644', b'\0binary'), ('obsolete', '100644', None),
                        ('tool', '100755', b'updated\xff')]
        self.review = ReviewResult('VERDICT: PASS\nEvidence: SYNTHETIC_REVIEW_MARKER')
        self.settings = {'image': 'sha256:' + 'a' * 64, 'timeout': 3,
                         'commands': [[name, 'synthetic argument; not a shell command']
                                      for name in ('first', 'second')]}
        self.identity = ('run', 'project', 'issue', 'team/code')
        fake = self.root / 'fake-docker'
        fake.write_text(f'#!{sys.executable}\n{FAKE}')
        fake.chmod(0o700)
        self.enterContext(patch('factory_verify.DOCKER', str(fake)))
        self.log = self.root / 'docker.log'

    def verify(self, cancelled=lambda: False):
        return verify(self.root, *self.identity, self.repo, self.revision, self.changes,
                      self.review, self.settings, cancelled)

    def test_shift_repairs_once_then_promotes_exact_verified_change(self):
        board = DemoBoard()
        board.project = 'project'
        goal, issue = board.add('Goal'), board.add('Check')
        claims = Claims(Store(self.root / 'db'), board.project)
        upstream = publication.UPSTREAM
        self.repo.update(github=upstream, fork=publication.FORK, branch='main')
        attempts = []

        async def propose(event, *args, **kwargs):
            attempts.append(event['key'])
            return self.changes, self.review

        self.enterContext(patch.object(publication, 'BASE', self.revision))
        publisher = publication.FixturePublisher()
        publisher.original = [dict(path=p, mode='100644', type='blob', sha='5' * 40)
                              for p in ('keep', 'obsolete', 'tool')]
        runner = SimpleNamespace(propose=propose, repos={upstream: self.repo}, publisher=publisher,
                                 revision=lambda _: self.revision)
        self.settings['commands'] = [['retry', 'synthetic argument; not a shell command']]
        shift = Shift(board, claims, runner, self.root, dict(goal=goal, repository=upstream, mode='patch',
                      tasks={issue: ['tool', 'new', 'obsolete']}, repairs=1, turn_limit=4, verify=self.settings))
        asyncio.run(shift.run())
        self.assertEqual(len(set(attempts)), 2)
        self.assertEqual(claims.spent(), 4)
        self.assertEqual(board.cards[issue]['state'], 'In Review')
        self.assertNotIn('SYNTHETIC_REVIEW_MARKER', str(board.messages))
        with self.assertRaises(WorkerError):
            shift.promote(attempts[-1], runner, lambda: False, lambda _: False)
        self.assertFalse(publisher.writes)
        for _ in range(2):
            self.assertEqual(shift.promote(attempts[-1], runner, lambda: False, lambda i: i == issue), publication.URL)
        self.assertEqual(publisher.events.count('/pulls'), 1)
        self.assertEqual(set(publisher.blobs.values()), {b'updated\xff', b'\0binary'})
        self.assertEqual(len(attempts), 2)

    def test_infrastructure_or_bad_review_does_not_spend_a_repair(self):
        board = DemoBoard()
        goal, issue = board.add('Goal'), board.add('Check')
        claims = Claims(Store(self.root / 'db'), 'project')

        async def propose(*args, **kwargs):
            return self.changes, self.review

        runner = SimpleNamespace(propose=propose, repos={'team/code': self.repo}, revision=lambda _: self.revision)
        self.settings['commands'] = [['infra'], ['later']]
        shift = Shift(board, claims, runner, self.root, dict(goal=goal, repository='team/code', mode='patch',
                      tasks={issue: ['.']}, repairs=1, turn_limit=10, verify=self.settings))
        for attempt, review in enumerate((self.review, None, ReviewResult('VERDICT: PASS\nEvidence:')), 1):
            with self.subTest(attempt=attempt), patch.object(self, 'review', review):
                board.cards[issue]['state'] = 'Todo'
                asyncio.run(shift.run())
                self.assertEqual(claims.spent(), 2 * attempt)
                self.assertEqual(board.cards[issue]['state'], 'Backlog')
                self.assertEqual(shift.latest(issue)['outcome'], 'failed')
        self.assertEqual(self.log.read_text().splitlines(), ['infra', 'cleanup'])

    def test_roundtrip_is_bound_to_run_context_policy_and_exact_changes(self):
        artifact = self.verify()
        self.assertRegex(artifact, r'^[0-9a-f]{64}$')
        self.assertEqual(self.log.read_text().splitlines(), ['first', 'second'])
        self.assertEqual(load(self.root, *self.identity, self.settings), (self.revision, self.changes, artifact))
        with self.assertRaises(WorkerError):
            load(self.root, 'run', 'project', 'other-issue', 'team/code', self.settings)
        with self.assertRaises(WorkerError):
            load(self.root, *self.identity, dict(self.settings, timeout=4))
        with self.assertRaises(WorkerError):
            self.verify()
        self.assertEqual(load(self.root, *self.identity, self.settings), (self.revision, self.changes, artifact))
        manifest, = (self.root / 'verified').glob('[0-9a-f]*')
        self.assertEqual(manifest.stat().st_mode & 0o777, 0o400)
        tag, payload = manifest.read_bytes().split(b'\n', 1)
        data = json.loads(payload)
        self.assertEqual(data['review'], self.review.evidence)
        self.assertEqual(data['checks'], [{'argv': argv, 'exit': 0, 'timed_out': False}
                                          for argv in self.settings['commands']])
        manifest.chmod(0o600)
        manifest.write_bytes(tag + b'\n' + payload.replace(b'100755', b'100644'))
        manifest.chmod(0o400)
        with self.assertRaises(WorkerError):
            load(self.root, *self.identity, self.settings)

    def test_verifier_can_read_snapshot_with_private_service_umask(self):
        code = ('import os,unittest; os.umask(0o077); '
                'from test_factory_verify import VerifyTest; '
                'result=unittest.TextTestRunner().run(VerifyTest("test_roundtrip_is_bound_to_run_context_policy_and_exact_changes")); '
                'raise SystemExit(not result.wasSuccessful())')
        subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).parent, check=True, capture_output=True)

    def test_failed_or_interrupted_check_never_yields_artifact(self):
        for command, timeout, cancel in (('fail', 3, False), ('wait', 0.3, False), ('wait', 3, True)):
            with self.subTest(command=command, cancel=cancel):
                self.log.unlink(missing_ok=True)
                self.settings.update(commands=[[command], ['later']], timeout=timeout)
                with self.assertRaisesRegex(WorkerError, 'cancelled' if cancel else 'did not pass'):
                    self.verify(lambda: cancel and self.log.exists() and 'wait\n' in self.log.read_text())
                with self.assertRaises(WorkerError):
                    load(self.root, *self.identity, self.settings)
                path, = (self.root / 'verified').glob('*.checks')
                self.assertEqual(path.stat().st_mode & 0o777, 0o400)
                checks = json.loads(path.read_bytes())['checks']
                self.assertEqual(checks[0]['exit'], 17 if command == 'fail' else None)
                self.assertEqual(checks[0]['timed_out'], command == 'wait' and not cancel)
                self.assertEqual(checks[1], {'argv': ['later'], 'skipped': True})
                path.unlink()
                actions = self.log.read_text().splitlines() if self.log.exists() else []
                if command == 'fail':
                    self.assertEqual(actions, ['fail', 'cleanup'])
                elif cancel:
                    self.assertEqual(actions, ['wait', 'cleanup'])
                else:
                    self.assertIn(actions, (['wait', 'cleanup'], ['cleanup']))

    def test_invalid_inputs_do_not_start_checks(self):
        for field, value in (('changes', [('../outside', '100644', b'bad')]),
                             ('changes', [('obsolete', '100755', None)]),
                             ('settings', dict(self.settings, image='image:latest')),
                             ('settings', dict(self.settings, commands=[])),
                             ('review', None)):
            with self.subTest(field=field), patch.object(self, field, value):
                with self.assertRaises(WorkerError):
                    self.verify()
                self.assertFalse(self.log.exists())
