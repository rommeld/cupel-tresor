import base64
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

from factory_publish import INSPECTION, promote, recover_notices, uncertain
from linear_agent import Store
from linear_agent_worker import Publisher, Stopped, WorkerError


UPSTREAM, FORK = 'pilot/source', 'pilot-fork/source'
BASE, ORIGINAL, TREE, HEAD = ('1' * 40, '2' * 40, '3' * 40, '4' * 40)
URL = f'https://github.com/{UPSTREAM}/pull/7'
ARTIFACT = 'artifact-verified'


class FixturePublisher(Publisher):
    def __init__(self, revision=None):
        super().__init__('fixture-upstream', 'fixture-fork')
        self.base = self.base_commit = revision or BASE
        self.writes = []
        self.events = []
        self.blobs = {}
        self.original = [dict(path=path, mode='100644', type='blob', sha='5' * 40)
                         for path in ('keep', 'discard', 'script')]
        self.tree = None
        self.ref = None
        self.pr = None
        self.lose = None
        self.mismatch = None
        self.on_write = lambda: None

    def api(self, repo, path, token, body=None):
        if token != (self.fork_token if repo == FORK else self.upstream_token):
            raise AssertionError('The fixture request used the wrong capability.')
        if body is not None:
            self.writes.append((repo, path, body))
            self.events.append(path)
            self.on_write()
        match (repo, path):
            case ('pilot-fork/source', ''):
                return {'private': True, 'fork': True, 'parent': {'full_name': UPSTREAM}}
            case ('pilot/source', ''):
                return {'private': True, 'default_branch': 'main'}
            case ('pilot/source', '/git/ref/heads/main'):
                self.events.append('base')
                return {'object': {'sha': self.base}}
            case ('pilot/source', value) if value == f'/git/commits/{self.base_commit}':
                return {'sha': self.base_commit, 'tree': {'sha': ORIGINAL}}
            case ('pilot/source', value) if value == f'/git/trees/{ORIGINAL}?recursive=1':
                return {'sha': ORIGINAL, 'truncated': False, 'tree': self.original}
            case ('pilot-fork/source', '/git/blobs'):
                content = base64.b64decode(body['content'], validate=True)
                sha = hashlib.sha1(f'blob {len(content)}\0'.encode() + content, usedforsecurity=False).hexdigest()
                self.blobs[sha] = content
                return {'sha': sha}
            case ('pilot-fork/source', '/git/trees'):
                files = {row['path']: row.copy() for row in self.original if body['base_tree'] == ORIGINAL}
                for row in body['tree']:
                    if row['sha'] is None:
                        del files[row['path']]
                    else:
                        files[row['path']] = row.copy()
                if self.mismatch == 'tree':
                    del files['keep']
                self.tree = list(files.values())
                for directory in sorted({p.rsplit('/', 1)[0] for p in files if '/' in p}):
                    self.tree.append(dict(path=directory, mode='040000', type='tree', sha='6' * 40))
                return {'sha': TREE}
            case ('pilot-fork/source', value) if value == f'/git/trees/{TREE}?recursive=1':
                return {'sha': TREE, 'truncated': False, 'tree': self.tree}
            case ('pilot-fork/source', '/git/commits'):
                self.commit = {'sha': HEAD, 'tree': {'sha': body['tree']},
                               'parents': [{'sha': sha} for sha in body['parents']]}
                return self.commit
            case ('pilot-fork/source', value) if value == f'/git/commits/{HEAD}':
                return self.commit
            case ('pilot-fork/source', '/git/refs'):
                self.ref = (body['ref'].removeprefix('refs/heads/'), body['sha'])
                if self.lose == 'ref':
                    raise TimeoutError
                return {}
            case ('pilot-fork/source', value) if self.ref and value == f'/git/ref/heads/{self.ref[0]}':
                return {'object': {'sha': self.ref[1]}}
            case ('pilot/source', '/pulls'):
                owner, ref = body['head'].split(':', 1)
                self.pr = {'html_url': URL, 'draft': body['draft'], 'state': 'open',
                           'head': {'sha': '0' * 40 if self.mismatch == 'head' else self.ref[1], 'ref': ref,
                                    'repo': {'full_name': f"{owner}/{body['head_repo']}"}},
                           'base': {'sha': self.base, 'ref': body['base'], 'repo': {'full_name': UPSTREAM}}}
                if self.lose == 'draft':
                    raise TimeoutError
                return {'html_url': URL}
            case ('pilot/source', '/pulls/7'):
                return self.pr
        raise AssertionError(f'Unexpected fixture route: {path}')


class FixtureBoard:
    project = 'project'
    state = 'In Review'
    lose = False
    unavailable = False

    def __init__(self):
        self.issue = str(uuid4())
        self.comments = []

    def read(self):
        return {self.issue: {'state': self.state}}

    def comment(self, issue, body, key):
        if self.unavailable:
            raise TimeoutError
        if any(previous == key for _, _, previous in self.comments):
            return
        self.comments.append((issue, body, key))
        if self.lose:
            raise TimeoutError


class PromotionTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(root / 'state.sqlite3')
        self.board = FixtureBoard()
        self.publisher = FixturePublisher()
        self.stopped = False

    def promote(self, authorize=None, *, run='run', artifact=ARTIFACT):
        if authorize is None:
            def authorize():
                self.publisher.events.append('authorize')
                return True
        return promote(self.store, self.board, self.publisher, dict(github=UPSTREAM, fork=FORK, branch='main'),
                       self.board.project, self.board.issue, run, BASE,
                       [('script', '100755', b'\x00\xff\r\n'), ('discard', '100644', None)], artifact,
                       lambda: self.stopped, authorize)

    def test_exact_draft_head_and_comment_are_bound_and_completed_replay_is_read_only(self):
        self.assertEqual(self.promote(), URL)
        self.assertEqual(self.publisher.events[:4], ['base', 'authorize', 'base', '/git/blobs'])
        self.assertEqual([(target, route) for target, route, _ in self.publisher.writes],
                         [(FORK, '/git/blobs'), (FORK, '/git/trees'), (FORK, '/git/commits'),
                          (FORK, '/git/refs'), (UPSTREAM, '/pulls')])
        files = {row['path']: row for row in self.publisher.tree}
        self.assertEqual(set(files), {'keep', 'script'})
        self.assertEqual(files['keep'], self.publisher.original[0])
        self.assertEqual((files['script']['mode'], self.publisher.blobs[files['script']['sha']]),
                         ('100755', b'\x00\xff\r\n'))
        self.assertEqual(self.publisher.ref[1], HEAD)
        self.assertIs(self.publisher.pr['draft'], True)
        self.assertEqual(self.board.comments, [(
            self.board.issue, f'Draft PR: {URL}\nBase revision: `{BASE}`\nExact head: `{HEAD}`\n'
            'Verification: review and required checks passed.',
            f'status:project:{self.board.issue}:run:promotion')])
        self.assertEqual(uncertain(self.store, self.board.project), set())
        self.assertEqual(self.board.state, 'In Review')
        self.store = Store(self.store.path)
        self.assertEqual(self.promote(), URL)
        with self.assertRaisesRegex(WorkerError, 'authorization'):
            self.promote(lambda: False)
        self.publisher.pr['head']['sha'] = '0' * 40
        with self.assertRaisesRegex(WorkerError, 'draft does not match'):
            self.promote()
        with self.assertRaisesRegex(WorkerError, 'already bound'):
            self.promote(run='other')
        self.board.issue = str(uuid4())
        with self.assertRaisesRegex(WorkerError, 'already bound'):
            self.promote()
        self.assertEqual((len(self.publisher.writes), len(self.board.comments)), (5, 1))

    def test_moved_base_revocation_and_non_review_do_not_reserve_or_write(self):
        self.publisher.base = '0' * 40
        with self.assertRaisesRegex(WorkerError, 'no longer matches'):
            self.promote(lambda: self.fail('Should not authorize a stale base.'))
        self.publisher.base = BASE
        for answer in (False, None):
            with self.assertRaisesRegex(WorkerError, 'authorization'):
                self.promote(lambda: answer)
        self.board.state = 'In Progress'
        with self.assertRaisesRegex(WorkerError, 'In Review'):
            self.promote()
        self.assertEqual((self.publisher.writes, self.board.comments), ([], []))
        self.assertIsNone(self.store.one('SELECT * FROM factory_promotion'))

    def test_lost_response_blocks_replay_and_recovers_notice_across_restart(self):
        for stage in ('ref', 'draft', 'comment'):
            with self.subTest(stage=stage):
                self.board = FixtureBoard()
                self.publisher = FixturePublisher()
                artifact = f'{ARTIFACT}-{stage}'
                self.publisher.lose = stage
                self.board.lose = stage == 'comment'
                self.board.unavailable = stage != 'comment'
                with self.assertRaises(WorkerError):
                    self.promote(run=stage, artifact=artifact)
                self.assertEqual(self.publisher.pr is not None, stage != 'ref')
                self.assertEqual(len(self.board.comments), 2 if stage == 'comment' else 0)
                self.store = Store(self.store.path)
                row = self.store.one('SELECT ref,head,tree,url,complete FROM factory_promotion WHERE run=?', stage)
                self.assertEqual((row['ref'], row['head'], row['tree'], row['url'], row['complete']),
                                 (*self.publisher.ref, TREE, URL if stage == 'comment' else None, 0))
                self.assertIn(self.board.issue, uncertain(self.store, self.board.project))
                self.assertEqual(uncertain(self.store, 'other-project'), set())
                self.board.unavailable = self.board.lose = False
                for _ in range(2):
                    recover_notices(self.store, self.board, self.board.project)
                self.assertEqual([body for _, body, key in self.board.comments if key.endswith(':inspection')],
                                 [INSPECTION])
                counts = len(self.publisher.writes), len(self.board.comments)
                with self.assertRaisesRegex(WorkerError, 'Unresolved promotion'):
                    self.promote(run=stage, artifact=artifact)
                self.assertEqual((len(self.publisher.writes), len(self.board.comments)), counts)

    def test_tree_or_draft_mismatch_never_reports_success(self):
        for kind in ('tree', 'head'):
            with self.subTest(kind=kind):
                self.board = FixtureBoard()
                self.publisher.mismatch = kind
                with self.assertRaisesRegex(WorkerError, 'differs from the exact artifact|draft does not match'):
                    self.promote(run=kind, artifact=kind)
                self.assertEqual([body for _, body, _ in self.board.comments], [INSPECTION])
                self.assertEqual(self.publisher.pr is not None, kind == 'head')

    def test_cancellation_after_first_write_leaves_unresolved_intent(self):
        def cancel():
            self.stopped = True

        self.publisher.on_write = cancel
        with self.assertRaises(Stopped):
            self.promote()
        self.assertEqual([path for _, path, _ in self.publisher.writes], ['/git/blobs'])
        self.assertEqual([body for _, body, _ in self.board.comments], [INSPECTION])
        self.stopped = False
        with self.assertRaisesRegex(WorkerError, 'Unresolved promotion'):
            self.promote()

    def test_base_move_during_object_creation_never_creates_ref_or_draft(self):
        def move():
            self.publisher.base = '0' * 40

        self.publisher.on_write = move
        with self.assertRaisesRegex(WorkerError, 'no longer matches'):
            self.promote()
        self.assertIsNone(self.publisher.ref)
        self.assertIsNone(self.publisher.pr)
        self.assertEqual([body for _, body, _ in self.board.comments], [INSPECTION])
        with self.assertRaisesRegex(WorkerError, 'Unresolved promotion'):
            self.promote()

    def test_revocation_between_first_write_and_draft_stops_publication(self):
        for last_write, has_ref in (('/git/blobs', False), ('/git/refs', True)):
            with self.subTest(last_write=last_write):
                self.publisher = FixturePublisher()
                self.board = FixtureBoard()

                def authorize():
                    return all(route != last_write for _, route, _ in self.publisher.writes)

                with self.assertRaisesRegex(WorkerError, 'authorization'):
                    self.promote(authorize, run=last_write, artifact=f'fixture-{has_ref}')
                self.assertEqual(self.publisher.ref is not None, has_ref)
                self.assertIsNone(self.publisher.pr)

    def test_moved_base_or_fork_ref_during_final_authorization_prevents_draft(self):
        for moved, message in (('base', 'no longer matches'), ('ref', 'new fork ref does not match')):
            with self.subTest(moved=moved):
                self.publisher = FixturePublisher()
                self.board = FixtureBoard()

                def authorize():
                    if self.publisher.ref:
                        if moved == 'base':
                            self.publisher.base = '0' * 40
                        else:
                            self.publisher.ref = (self.publisher.ref[0], '0' * 40)
                    return True

                with self.assertRaisesRegex(WorkerError, message):
                    self.promote(authorize, run=moved, artifact=f'fixture-{moved}')
                self.assertIsNone(self.publisher.pr)
                self.assertIn(self.board.issue, uncertain(self.store, self.board.project))

    def test_lost_draft_blocks_a_different_run_on_the_same_issue(self):
        self.publisher.lose = 'draft'
        with self.assertRaises(WorkerError):
            self.promote()
        self.store = Store(self.store.path)
        self.publisher.lose = None
        writes = len(self.publisher.writes)
        with self.assertRaisesRegex(WorkerError, 'Unresolved promotion'):
            self.promote(run='alternate', artifact='other-artifact')
        self.assertEqual(len(self.publisher.writes), writes)

    def test_hard_exit_after_draft_write_recovers_only_the_inspection_notice(self):
        marker = self.store.path.with_name('fixture-draft-written')
        child = subprocess.run([sys.executable, '-B', '-c', '''
import os
from pathlib import Path
import sys
from test_factory_publish import FixtureBoard, FixturePublisher, PromotionTest, Store

class CrashAfterDraft(FixturePublisher):
    def api(self, repo, path, token, body=None):
        response = super().api(repo, path, token, body)
        if path == '/pulls' and body is not None:
            assert self.pr is not None
            Path(sys.argv[3]).touch()
            os._exit(73)
        return response

case = PromotionTest()
case.store = Store(Path(sys.argv[1]))
case.board = FixtureBoard()
case.board.issue = sys.argv[2]
case.publisher = CrashAfterDraft()
case.stopped = False
case.promote()
''', str(self.store.path), self.board.issue, str(marker)], cwd=Path(__file__).resolve().parent, timeout=10)
        self.assertEqual(child.returncode, 73)
        self.assertTrue(marker.exists())
        self.store = Store(self.store.path)
        self.assertEqual(uncertain(self.store, self.board.project), {self.board.issue})
        self.assertEqual(self.store.one('SELECT head, notified FROM factory_promotion'), {'head': HEAD, 'notified': 0})
        for _ in range(2):
            recover_notices(self.store, self.board, self.board.project)
        self.assertEqual(self.board.comments, [(self.board.issue, INSPECTION,
                                               f'status:project:{self.board.issue}:run:inspection')])
        with self.assertRaisesRegex(WorkerError, 'Unresolved promotion'):
            self.promote()
        self.assertEqual(self.publisher.writes, [])


if __name__ == '__main__':
    unittest.main()
