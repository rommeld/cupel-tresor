import base64
import hashlib
from pathlib import Path
import tempfile
import unittest

from factory_publish import promote
from linear_agent import Store
from linear_agent_worker import Publisher, Stopped, WorkerError


UPSTREAM, FORK = 'pilot/source', 'pilot-fork/source'
BASE, ORIGINAL, TREE, HEAD = ('1' * 40, '2' * 40, '3' * 40, '4' * 40)
URL = f'https://github.com/{UPSTREAM}/pull/7'
ARTIFACT = 'artifact-verified'


class FixturePublisher(Publisher):
    def __init__(self):
        super().__init__('fixture-upstream', 'fixture-fork')
        self.base = BASE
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
            case ('pilot/source', value) if value == f'/git/commits/{BASE}':
                return {'sha': BASE, 'tree': {'sha': ORIGINAL}}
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

    def __init__(self):
        self.comments = []

    def read(self):
        return {'issue': {'state': self.state}}

    def comment(self, issue, body, key):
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
            authorize = lambda: self.publisher.events.append('authorize')
        return promote(self.store, self.board, self.publisher, dict(github=UPSTREAM, fork=FORK, branch='main'),
                       'project', 'issue', run, BASE, [('script', '100755', b'\x00\xff\r\n'),
                                                      ('discard', '100644', None)], artifact,
                       lambda: self.stopped, authorize)

    def test_exact_draft_head_and_comment_are_bound_and_completed_replay_is_read_only(self):
        self.assertEqual(self.promote(), URL)
        self.assertEqual(self.publisher.events[:3], ['base', 'authorize', '/git/blobs'])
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
        self.assertEqual(self.board.comments, [('issue', f'Draft PR: {URL}\nArtifact: `{ARTIFACT}`\nExact head: `{HEAD}`',
                                                'status:project:issue:run:promotion')])
        self.assertEqual(self.board.state, 'In Review')
        self.store = Store(self.store.path)
        self.assertEqual(self.promote(), URL)
        with self.assertRaisesRegex(WorkerError, 'already bound'):
            self.promote(run='other')
        self.assertEqual((len(self.publisher.writes), len(self.board.comments)), (5, 1))

    def test_moved_base_revocation_and_non_review_do_not_reserve_or_write(self):
        self.publisher.base = '0' * 40
        with self.assertRaisesRegex(WorkerError, 'no longer matches'):
            self.promote(lambda: self.fail('Should not authorize a stale base.'))
        self.publisher.base = BASE
        with self.assertRaisesRegex(WorkerError, 'authorization'):
            self.promote(lambda: False)
        self.board.state = 'In Progress'
        with self.assertRaisesRegex(WorkerError, 'In Review'):
            self.promote()
        self.assertEqual((self.publisher.writes, self.board.comments), ([], []))
        self.assertIsNone(self.store.one('SELECT * FROM factory_promotion'))

    def test_lost_draft_or_comment_response_blocks_replay_across_restart(self):
        for stage in ('draft', 'comment'):
            with self.subTest(stage=stage):
                artifact = f'{ARTIFACT}-{stage}'
                self.publisher.lose = stage
                self.board.lose = stage == 'comment'
                with self.assertRaises(WorkerError):
                    self.promote(run=stage, artifact=artifact)
                self.assertIsNotNone(self.publisher.pr)
                self.assertEqual(len(self.board.comments), int(stage == 'comment'))
                self.store = Store(self.store.path)
                row = self.store.one('SELECT ref,head,tree,url,complete FROM factory_promotion WHERE run=?', stage)
                self.assertEqual((row['ref'], row['head'], row['tree'], row['url'], row['complete']),
                                 (*self.publisher.ref, TREE, URL if stage == 'comment' else None, 0))
                counts = len(self.publisher.writes), len(self.board.comments)
                with self.assertRaisesRegex(WorkerError, 'Unresolved promotion'):
                    self.promote(run=stage, artifact=artifact)
                self.assertEqual((len(self.publisher.writes), len(self.board.comments)), counts)

    def test_tree_or_draft_mismatch_never_reports_success(self):
        for kind in ('tree', 'head'):
            with self.subTest(kind=kind):
                self.publisher.mismatch = kind
                with self.assertRaisesRegex(WorkerError, 'differs from the exact artifact|draft does not match'):
                    self.promote(run=kind, artifact=kind)
                self.assertEqual(self.board.comments, [])
                self.assertEqual(self.publisher.pr is not None, kind == 'head')

    def test_cancellation_after_first_write_leaves_unresolved_intent(self):
        def cancel():
            self.stopped = True

        self.publisher.on_write = cancel
        with self.assertRaises(Stopped):
            self.promote()
        self.assertEqual([path for _, path, _ in self.publisher.writes], ['/git/blobs'])
        self.assertEqual(self.board.comments, [])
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
        self.assertEqual(self.board.comments, [])
        with self.assertRaisesRegex(WorkerError, 'Unresolved promotion'):
            self.promote()


if __name__ == '__main__':
    unittest.main()
