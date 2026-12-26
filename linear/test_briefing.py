from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from briefing import PROJECT, briefing
from factory_claims import Claims
from floor import Snapshot
from linear_agent import Store
from local_board import LocalBoard


class BriefingTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.repo = self.root / 'private-repo'
        self.repo.mkdir()
        self.git('init', '-q', str(self.repo))

    def git(self, *args):
        return subprocess.run(['git', *args], check=True, capture_output=True, text=True).stdout.strip()

    def board(self):
        root = self.repo / '.git' / 'tresor-local'
        root.mkdir(mode=0o700)
        store = Store(root / 'local.sqlite3')
        return store, LocalBoard(store, PROJECT)

    def files(self):
        return {str(p.relative_to(self.root)): p.read_bytes()
                for p in self.root.rglob('*') if p.is_file()}

    def test_unborn_subdirectory_is_read_only_and_prints_nothing(self):
        subdir = self.repo / 'src'
        subdir.mkdir()
        (self.repo / 'pyproject.toml').write_text('private content not parsed')
        (self.repo / 'package.json').write_text('invalid JSON')
        before = self.files()
        with redirect_stdout(StringIO()) as out, patch('subprocess.Popen', side_effect=AssertionError):
            text, repo = briefing(subdir)
        self.assertEqual(repo, self.repo)
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(self.files(), before)
        self.assertFalse((self.repo / '.git' / 'tresor-local').exists())
        self.assertIn('JavaScript/TypeScript, Python', text)
        self.assertIn('unavailable (not verified empty)', text)
        self.assertIn('Now (board In Progress, not live processes): unknown', text)
        self.assertIn('cupel-tresor demo; cupel-tresor preview', text)
        self.assertNotIn(str(self.root), text)
        self.assertNotIn('private', text)

    def test_no_checkout_nonexistent_and_malformed_pointers(self):
        for path in (self.root, self.root / 'missing', self.repo / 'missing'):
            with self.subTest(path=path):
                text, repo = briefing(path)
                self.assertIsNone(repo)
                self.assertIn('Repository: unavailable', text)
                self.assertNotIn("add 'Task'", text)
        other = self.root / 'other'
        other.mkdir()
        for pointer in ('bad', 'gitdir: missing', 'gitdir: ' + 'x' * 5000):
            (other / '.git').write_text(pointer)
            self.assertIsNone(briefing(other)[1])

    def test_empty_queue_is_not_unavailable(self):
        self.board()
        before = self.files()
        text, repo = briefing(self.repo)
        self.assertEqual(repo, self.repo)
        self.assertIn('Local queue: empty', text)
        self.assertIn('Next (candidates, not authorization): none in local snapshot', text)
        self.assertNotIn('inspect LOCAL-', text)
        self.assertEqual(self.files(), before)

    def test_snapshot_categories_paused_held_stale_and_private_data(self):
        store, board = self.board()
        first = board.add('SECRET TITLE\x1b[31m', ['secret/path'])
        board.add('Private blocked', ['other'], [first])
        active = board.add('Private active', ['active'])
        review = board.add('Private review', ['review'])
        stale = board.add('Private stale', ['stale'])
        board.transition(active, 'Todo', 'In Progress')
        board.transition(review, 'Todo', 'In Review')
        claims = Claims(store, PROJECT)
        claims.acquire(stale, 'worker-1', 30)
        store.save('UPDATE factory_claim SET expires=0 WHERE issue=?', stale)
        (self.repo / '.git' / 'tresor-local' / f'{PROJECT}.paused').touch()
        before = self.files()
        text, _ = briefing(self.repo)
        self.assertIn('watch paused', text)
        self.assertIn('Now (board In Progress, not live processes): LOCAL-3', text)
        self.assertIn('Next (candidates, not authorization): LOCAL-1', text)
        self.assertIn('Blocked (dependencies/held/stale/outcomes): LOCAL-2, LOCAL-5', text)
        self.assertIn('Needs review (local board only): LOCAL-4', text)
        self.assertIn('Held: LOCAL-5; stale claims: LOCAL-5', text)
        self.assertIn('cupel-tresor inspect LOCAL-1', text)
        self.assertIn("cupel-tresor add 'Task' --path FILE", text)
        self.assertIn('Limits, processes, Linear, and review results: unknown', text)
        for private in ('SECRET', 'secret/path', str(self.root), '\x1b', 'Private'):
            self.assertNotIn(private, text)
        self.assertEqual(self.files(), before)

    def test_linked_worktree_uses_shared_snapshot(self):
        self.git('-C', str(self.repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 '-c', 'core.hooksPath=/dev/null', 'commit', '--allow-empty', '-qm', 'Fixture')
        worktree = self.root / 'linked'
        self.git('-C', str(self.repo), 'worktree', 'add', '--detach', str(worktree))
        _, board = self.board()
        board.add('Private', ['src'])
        before = self.files()
        text, repo = briefing(worktree)
        self.assertEqual(repo, worktree)
        self.assertIn('Next (candidates, not authorization): LOCAL-1', text)
        self.assertEqual(self.files(), before)

    def test_unavailable_corrupt_and_unsafe_state(self):
        store, _ = self.board()
        store.path.write_bytes(b'not sqlite')
        text, _ = briefing(self.repo)
        self.assertIn('unavailable (not verified empty)', text)
        self.assertNotIn('none in local snapshot', text)
        store.path.parent.chmod(0o755)
        self.assertIn('unavailable (not verified empty)', briefing(self.repo)[0])

    def test_reads_committed_wal_without_changing_files_or_waiting_for_writer(self):
        store, board = self.board()
        issue = board.add('Private', ['src'])
        with store.db() as writer:
            writer.execute('BEGIN IMMEDIATE')
            writer.execute('UPDATE local_issue SET state=? WHERE issue=?', ('In Progress', issue))
            before = self.files()
            text, _ = briefing(self.repo)
            self.assertIn('Now (board In Progress, not live processes): none in local snapshot', text)
            self.assertIn('Next (candidates, not authorization): LOCAL-1', text)
            self.assertEqual(self.files(), before)

    def test_malformed_dependencies_are_unavailable_not_empty(self):
        store, board = self.board()
        issue = board.add('Private', ['src'])
        for value in ('null', '123', '{invalid', '["missing"]'):
            with self.subTest(value=value):
                store.save('UPDATE local_issue SET blockers=? WHERE issue=?', value, issue)
                before = self.files()
                text, _ = briefing(self.repo)
                if value == '["missing"]':
                    self.assertIn('Held: LOCAL-1', text)
                    self.assertIn('Next (candidates, not authorization): none in local snapshot', text)
                else:
                    self.assertIn('unavailable (not verified empty)', text)
                self.assertEqual(self.files(), before)

    def test_safe_ids_bounded_output_and_unknown_snapshot_messages(self):
        rows = [dict(id=f'LOCAL-{n}', state='Todo', paths=1, waiting=[], worker='', outcome='')
                for n in range(1, 21)]
        rows += [rows[0] | {'id': 'LOCAL-99\x1b[31m'}]
        with patch('briefing.LocalData.read', return_value=Snapshot(rows, ((), None))):
            text, _ = briefing(self.repo)
        self.assertIn('LOCAL-1, LOCAL-2, LOCAL-3, LOCAL-4, LOCAL-5 (+15 more)', text)
        self.assertNotIn('LOCAL-99', text)
        for message in ('Local queue changed. Retrying.', 'untrusted\x1b[31m'):
            with patch('briefing.LocalData.read', return_value=Snapshot(rows, message=message)):
                text, _ = briefing(self.repo)
            self.assertIn('Now (board In Progress, not live processes): unknown', text)
            self.assertNotIn('LOCAL-1', text)
            self.assertNotIn('\x1b', text)


if __name__ == '__main__':
    unittest.main()
