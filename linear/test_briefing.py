from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from briefing import PROJECT, briefing
from factory_claims import Claims
from floor import LocalData, Snapshot
from linear_agent import Store
from local_board import LocalBoard


class BriefingTest(unittest.TestCase):
    def test_first_run_is_not_an_error_or_confirmed_empty(self):
        text, _ = briefing(self.repo)
        self.assertIn('Local queue: not initialized', text)
        self.assertIn('first commit needed before worker runs', text)
        self.assertNotIn('preview', text)
        self.assertNotIn('unavailable', text)
        self.assertNotIn('empty', text)
        self.assertEqual(len(text.splitlines()), 10)
        self.assertTrue(all(len(line) <= 80 for line in text.splitlines()))

    def test_todo_retry_with_previous_failure_is_a_candidate(self):
        self.board()
        rows = [dict(id=f'LOCAL-{n}', state='Todo', paths=1, waiting=[],
                     worker='', outcome=outcome) for n, outcome in enumerate(
                         ('failed', 'verification_failed', 'blocked', 'clarification_required'), 1)]
        with patch('briefing.LocalData.read', return_value=Snapshot(rows, ((), None))):
            text, _ = briefing(self.repo)
        self.assertIn('Next: LOCAL-1, LOCAL-2, LOCAL-3, LOCAL-4', text)
        self.assertIn('Blocked: none', text)
        rows[1]['waiting'] = ['LOCAL-1']
        rows[2]['worker'] = 'Stale'
        rows[3]['state'] = 'Backlog'
        rows.append(rows[0] | {'id': 'LOCAL-5'})
        with patch('briefing.LocalData.read', return_value=Snapshot(
                rows, ((), None), held=frozenset({'LOCAL-5'}))):
            text, _ = briefing(self.repo)
        self.assertIn('Next: LOCAL-1\n', text)
        self.assertIn('Blocked: LOCAL-2, LOCAL-3, LOCAL-4, LOCAL-5', text)

    def test_identity_is_never_exposed(self):
        self.repo = self.repo.rename(self.root / 'private\x1b[31m name')
        text, _ = briefing(self.repo)
        self.assertNotIn('private', text)
        self.assertNotIn('\x1b', text)
        self.assertNotIn(str(self.root), text)
        self.assertTrue(all(len(line) <= 80 for line in text.splitlines()))

    def test_committed_head_and_packed_refs_without_executing_repo(self):
        self.git('-C', str(self.repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 '-c', 'core.hooksPath=/dev/null', 'commit', '--allow-empty', '-qm', 'Fixture')
        head = self.git('-C', str(self.repo), 'rev-parse', '--short=12', 'HEAD')
        for packed in (False, True):
            if packed:
                self.git('-C', str(self.repo), 'pack-refs', '--all')
            before = self.files()
            with patch('subprocess.Popen', side_effect=AssertionError):
                text, _ = briefing(self.repo)
            self.assertIn('HEAD ' + head, text)
            self.assertNotIn('first commit', text)
            self.assertNotIn('preview', text)
            self.assertIn('Try next: Choose [t], then add a scoped task.', text)
            self.assertEqual(self.files(), before)

    def test_present_but_unreadable_or_unsafe_state_is_not_first_run(self):
        root = self.repo / '.git' / 'tresor-local'
        root.symlink_to(self.root / 'missing')
        text, _ = briefing(self.repo)
        self.assertIn('unreadable or unsafe (not verified empty)', text)
        self.assertNotIn('not initialized', text)
        self.assertIn('Try next: Check local state', text)
        root.unlink()
        root.mkdir(mode=0o700)
        with patch('briefing.LocalData.read', side_effect=PermissionError):
            text, _ = briefing(self.repo)
        self.assertIn('unreadable or unsafe (not verified empty)', text)
        self.assertIn('Now: unknown', text)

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
        self.assertIn('Local queue: not initialized', text)
        self.assertIn('Now: unknown', text)
        self.assertIn('first commit needed before worker runs', text)
        self.assertNotIn('preview', text)
        self.assertNotIn(str(self.root), text)
        self.assertNotIn('private', text)

    def test_no_checkout_nonexistent_and_malformed_pointers(self):
        for path in (self.root, self.root / 'missing', self.repo / 'missing'):
            with self.subTest(path=path):
                text, repo = briefing(path)
                self.assertIsNone(repo)
                self.assertIn('Repository: checkout missing', text)
                self.assertNotIn("add 'Task'", text)
                self.assertNotIn('preview', text)
                self.assertIn('Try next: Use --repo DIR', text)
        other = self.root / 'other'
        other.mkdir()
        for pointer in ('bad', 'gitdir: missing', 'gitdir: ' + 'x' * 5000):
            (other / '.git').write_text(pointer)
            self.assertIsNone(briefing(other)[1])

    def test_incomplete_git_layout_is_not_a_checkout(self):
        other = self.root / 'incomplete'
        other.mkdir()
        gitdir = other / '.git'
        gitdir.mkdir()
        (gitdir / 'HEAD').write_text('ref: refs/heads/main\n')
        for directories in ((), ('objects',), ('refs',)):
            with self.subTest(directories=directories):
                for name in directories:
                    (gitdir / name).mkdir()
                before = self.files()
                with patch('subprocess.Popen', side_effect=AssertionError):
                    text, repo = briefing(other)
                self.assertIsNone(repo)
                self.assertIn('Repository: checkout missing', text)
                self.assertEqual(self.files(), before)
                for name in directories:
                    (gitdir / name).rmdir()

    def test_empty_queue_is_not_unavailable(self):
        self.board()
        before = self.files()
        text, repo = briefing(self.repo)
        self.assertEqual(repo, self.repo)
        self.assertIn('Local queue: empty', text)
        self.assertIn('Next: none', text)
        self.assertNotIn('inspect LOCAL-', text)
        self.assertEqual(self.files(), before)

    def test_inspect_guidance_prioritizes_active_work_not_first_row(self):
        self.git('-C', str(self.repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 '-c', 'core.hooksPath=/dev/null', 'commit', '--allow-empty', '-qm', 'Fixture')
        self.board()
        closed = dict(id='LOCAL-1', state='Done', paths=1, waiting=[], worker='', outcome='')
        rows = [closed,
                closed | {'id': 'LOCAL-4', 'state': 'Todo'},
                closed | {'id': 'LOCAL-3', 'state': 'In Progress'},
                closed | {'id': 'LOCAL-2', 'state': 'Todo', 'waiting': ['LOCAL-3']},
                closed | {'id': 'LOCAL-5', 'state': 'In Review'}]
        for expected in ('LOCAL-5', 'LOCAL-2', 'LOCAL-3', 'LOCAL-4'):
            with self.subTest(expected=expected), patch(
                    'briefing.LocalData.read', return_value=Snapshot(rows, ((), None))):
                text, _ = briefing(self.repo)
                self.assertIn(f'Try next: Use inspect {expected} in this checkout.', text)
                self.assertNotIn('Choose [t]', text)
                self.assertNotIn(str(self.root), text)
            rows.pop()
        for remaining in (rows, []):
            with self.subTest(rows=remaining), patch(
                    'briefing.LocalData.read', return_value=Snapshot(remaining, ((), None))):
                text, _ = briefing(self.repo)
                self.assertIn('Try next: Choose [t], then add a scoped task.', text)
                self.assertNotIn('inspect LOCAL-', text)

    def test_snapshot_categories_paused_held_stale_and_private_data(self):
        self.git('-C', str(self.repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 '-c', 'core.hooksPath=/dev/null', 'commit', '--allow-empty', '-qm', 'Fixture')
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
        self.assertIn('Now: LOCAL-3', text)
        self.assertIn('Next: LOCAL-1', text)
        self.assertIn('Blocked: LOCAL-2, LOCAL-5', text)
        self.assertIn('Needs review: LOCAL-4', text)
        self.assertIn('Safety: external limits/processes unknown; no live checks', text)
        self.assertIn('Try next: Use inspect LOCAL-4 in this checkout.', text)
        self.assertNotIn('confirmed checkout session', text)
        self.assertEqual(len(text.splitlines()), 10)
        self.assertTrue(all(len(line) <= 80 for line in text.splitlines()))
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
        self.assertIn('Next: LOCAL-1', text)
        self.assertIn('HEAD ' + self.git('-C', str(worktree), 'rev-parse', '--short=12', 'HEAD'), text)
        self.assertEqual(self.files(), before)

    def test_unavailable_corrupt_and_unsafe_state(self):
        store, _ = self.board()
        store.path.write_bytes(b'not sqlite')
        text, _ = briefing(self.repo)
        self.assertIn('unreadable or unsafe (not verified empty)', text)
        self.assertNotIn('Next: none', text)
        store.path.parent.chmod(0o755)
        self.assertIn('unreadable or unsafe (not verified empty)', briefing(self.repo)[0])

    def test_fresh_committed_wal_is_unavailable_without_touching_files(self):
        store, board = self.board()
        issue = board.add('Private', ['src'])
        with store.db() as writer:
            writer.execute('UPDATE local_issue SET state=? WHERE issue=?', ('In Progress', issue))
            writer.commit()
            before = self.files()
            stamps = {p: (p.stat().st_mtime_ns, p.stat().st_ctime_ns)
                      for p in store.path.parent.iterdir()}
            text, _ = briefing(self.repo)
            self.assertEqual(self.files(), before)
            self.assertEqual({p: (p.stat().st_mtime_ns, p.stat().st_ctime_ns)
                              for p in store.path.parent.iterdir()}, stamps)
            self.assertIn('Now: unknown', text)
            self.assertIn('Local queue: unreadable or unsafe (not verified empty)', text)
            self.assertNotIn('LOCAL-1', text)

    def test_idle_read_is_immutable_and_wal_appearance_is_not_current(self):
        store, _ = self.board()
        connect = sqlite3.connect
        with patch('floor.sqlite3.connect', wraps=connect) as opened:
            text, _ = briefing(self.repo)
        self.assertIn('Local queue: empty', text)
        self.assertIn('immutable=1', opened.call_args.args[0])

        read_rows = LocalData.rows

        def wal_appears(source, db):
            rows = read_rows(source, db)
            store.path.with_name('local.sqlite3-wal').touch()
            return rows

        with patch('floor.LocalData.rows', wal_appears):
            text, _ = briefing(self.repo)
        self.assertIn('Now: unknown', text)
        self.assertNotIn('Local queue: empty', text)

    def test_wal_appearing_after_initial_check_is_not_current(self):
        store, _ = self.board()
        wal = store.path.with_name('local.sqlite3-wal')
        lexists = os.path.lexists

        def appears(path):
            if not wal.exists():
                wal.touch()
                return False
            return lexists(path)

        with patch('floor.os.path.lexists', side_effect=appears):
            text, _ = briefing(self.repo)
        self.assertIn('Now: unknown', text)
        self.assertNotIn('Local queue: empty', text)

    def test_nonregular_git_metadata_returns_unknown_promptly(self):
        gitdir = self.repo / '.git'
        (gitdir / 'HEAD').write_text('ref: refs/heads/main\n')
        for relative in ('refs/heads/main', 'packed-refs'):
            for kind in ('fifo', 'directory'):
                with self.subTest(relative=relative, kind=kind):
                    path = gitdir / relative
                    if kind == 'fifo':
                        os.mkfifo(path)
                    else:
                        path.mkdir()
                    try:
                        result = subprocess.run(
                            [sys.executable, '-c',
                             'from pathlib import Path; from briefing import briefing; '
                             'import sys; print(briefing(Path(sys.argv[1]))[0])', str(self.repo)],
                            cwd=Path(__file__).parent, capture_output=True, text=True,
                            timeout=2, check=True)
                        self.assertIn('HEAD unknown', result.stdout)
                    finally:
                        path.rmdir() if kind == 'directory' else path.unlink()

    def test_malformed_dependencies_are_unavailable_not_empty(self):
        store, board = self.board()
        issue = board.add('Private', ['src'])
        for value in ('null', '123', '{invalid', '["missing"]'):
            with self.subTest(value=value):
                store.save('UPDATE local_issue SET blockers=? WHERE issue=?', value, issue)
                before = self.files()
                text, _ = briefing(self.repo)
                if value == '["missing"]':
                    self.assertIn('Blocked: LOCAL-1', text)
                    self.assertIn('Next: none', text)
                else:
                    self.assertIn('unreadable or unsafe (not verified empty)', text)
                self.assertEqual(self.files(), before)

    def test_safe_ids_bounded_output_and_unknown_snapshot_messages(self):
        self.board()
        rows = [dict(id=f'LOCAL-{n}', state='Todo', paths=1, waiting=[], worker='', outcome='')
                for n in range(1, 21)]
        rows += [rows[0] | {'id': 'LOCAL-99\x1b[31m'}]
        with patch('briefing.LocalData.read', return_value=Snapshot(rows, ((), None))):
            text, _ = briefing(self.repo)
        self.assertIn('LOCAL-1, LOCAL-2, LOCAL-3, LOCAL-4, LOCAL-5 (+15 more)', text)
        self.assertNotIn('LOCAL-99', text)
        rows = [row | {'id': f'LOCAL-{10**18 + n}'} for n, row in enumerate(rows[:20])]
        with patch('briefing.LocalData.read', return_value=Snapshot(rows, ((), None))):
            text, _ = briefing(self.repo)
        self.assertTrue(all(len(line) <= 80 for line in text.splitlines()))
        self.assertIn('(+18 more)', text)
        for message in ('Local queue changed. Retrying.', 'untrusted\x1b[31m'):
            with patch('briefing.LocalData.read', return_value=Snapshot(rows, message=message)):
                text, _ = briefing(self.repo)
            self.assertIn('Now: unknown', text)
            self.assertNotIn('LOCAL-1', text)
            self.assertNotIn('\x1b', text)


if __name__ == '__main__':
    unittest.main()
