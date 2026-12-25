import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

from factory_claims import Claims
from linear_agent import Store
from test_factory_board import APP, BLOCKER, GraphFixture, PARENT, PROJECT, WORKSPACE


class PreviewTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.state = root / 'state'
        self.config = root / 'config.json'
        self.config.write_text(json.dumps(dict(GraphFixture.config, state=str(self.state),
            redirect_uri='https://example.invalid/linear/oauth/callback', repositories={'demo/repo': {}},
            factory=dict(goal=PARENT, repository='demo/repo', tasks={BLOCKER: ['.']}, turn_limit=3))))

    def preview(self):
        code = '''
from linear_agent import Linear, main
from test_factory_board import GraphFixture
api = GraphFixture()
def graph(self, query, variables, token):
    assert token == 'fixture-0' and query.startswith('query ')
    return api.graph(query, variables, token)
def exchange(*args, **kwargs):
    raise AssertionError('Preview attempted OAuth exchange')
Linear.graph = graph
Linear.exchange = exchange
main()
'''
        return subprocess.run([sys.executable, '-B', '-c', code, str(self.config), 'factory', 'preview'],
                              cwd=Path(__file__).resolve().parent, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'),
                              capture_output=True, text=True, timeout=5)

    def install(self, expires):
        self.state.mkdir(mode=0o700)
        store = Store(self.state / 'bridge.sqlite3')
        store.save('INSERT INTO installation VALUES (1,?,?,?)', WORKSPACE, APP,
                   json.dumps(dict(access_token='fixture-0', expires=expires)))
        return store

    def files(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.state.iterdir()}

    def test_missing_state_does_not_create_directory_or_database(self):
        for directory_exists in (False, True):
            if directory_exists:
                self.state.mkdir(mode=0o700)
            result = self.preview()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('initialized state', result.stderr)
            self.assertEqual(self.state.exists(), directory_exists)
            if directory_exists:
                self.assertEqual(self.files(), {})

    def test_preview_reads_durable_counts_without_touching_state(self):
        store = self.install(time.time() + 600)
        self.assertTrue(Claims(store, PROJECT).spend(3))
        before = self.files()
        result = self.preview()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Project turns: 1 of 3', result.stdout)
        self.assertEqual(self.files(), before)

    def test_expired_token_requires_refresh_outside_preview(self):
        self.install(0)
        before = self.files()
        result = self.preview()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('without refreshing', result.stderr)
        self.assertEqual(self.files(), before)

    def test_uncheckpointed_wal_is_not_silently_ignored(self):
        store = self.install(time.time() + 600)
        with store.db() as db:
            db.execute('INSERT INTO oauth VALUES (1,?,0)', ('fixture',))
            db.commit()
            before = self.files()
            result = self.preview()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('checkpointed', result.stderr)
            self.assertEqual(self.files(), before)
