"""Offline verification tests using real Git snapshots and a fake Docker client."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from factory_verify import load, verify
from linear_agent_worker import ReviewResult, WorkerError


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
elif command == 'fail':
    sys.exit(17)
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

    def test_failed_or_interrupted_check_never_yields_artifact(self):
        for command, timeout, cancel in (('fail', 3, False), ('wait', 0.3, False), ('wait', 3, True)):
            with self.subTest(command=command, cancel=cancel):
                self.log.unlink(missing_ok=True)
                self.settings.update(commands=[[command], ['later']], timeout=timeout)
                with self.assertRaisesRegex(WorkerError, 'cancelled' if cancel else 'did not pass'):
                    self.verify(lambda: cancel and self.log.exists() and 'wait\n' in self.log.read_text())
                with self.assertRaises(WorkerError):
                    load(self.root, *self.identity, self.settings)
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
