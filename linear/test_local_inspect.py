"""Offline coverage for local task inspection."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from uuid import uuid4

from briefing import briefing
from factory_claims import Claims
from linear_agent import Store
import local
from local_board import LocalBoard


class LocalInspectTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.root = local.private_root(self.repo / '.git')
        self.store = Store(self.root / 'local.sqlite3')
        self.board = LocalBoard(self.store, local.PROJECT)
        self.claims = Claims(self.store, local.PROJECT)
        self.shift = local.LocalShift(self.board, self.claims, None, self.root,
                                      dict(goal=self.board.goal, repository=local.REPO))

    def inspect(self, reference):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(local.main(['--repo', str(self.repo), 'inspect', reference]), 0)
        return output.getvalue()

    def result(self, issue, outcome):
        run = str(uuid4())
        self.store.save('''INSERT INTO factory_result
            (project, goal, repo, issue, run, outcome, artifact)
            VALUES (?, ?, ?, ?, ?, ?, ?)''',
            local.PROJECT, self.board.goal, local.REPO, issue, run, outcome, 'private-artifact')
        (self.root / f'{run}.txt').write_text('private-handoff secret cost prompt')
        return run

    def test_unrun_task_and_reference_forms(self):
        issue = self.board.add('private-title', ['alpha.txt', 'src/beta.py'])
        expected = ('LOCAL-1 Todo\nRole: builder\nPaths: alpha.txt, src/beta.py\nDependencies: none\n'
                    'Latest outcome: none\nRun: none\nWorktree: none\n')
        self.assertEqual(self.inspect('local-1'), expected)
        self.assertEqual(self.inspect(issue), expected)

    def test_paths_escape_control_characters_without_adding_output_lines(self):
        issue = self.board.add('fixture', ['src/line\n\r\t\x1b\x85\u2028\u202e.py'])
        self.assertEqual(self.inspect(issue),
                         'LOCAL-1 Todo\nRole: builder\nPaths: src/line\\n\\r\\t\\x1b\\x85\\u2028\\u202e.py\n'
                         'Dependencies: none\nLatest outcome: none\nRun: none\nWorktree: none\n')

    def test_direct_dependencies_latest_result_and_private_fields(self):
        first = self.board.add('private-first', ['first.txt'])
        second = self.board.add('private-second', ['second.txt'], [first])
        issue = self.board.add('private-title', ['third.txt'], [second])
        self.board.comment(issue, 'private-comment secret', 'fixture')
        self.board.transition(issue, 'Todo', 'Backlog')
        old = self.result(issue, 'completed')
        run = self.result(issue, 'blocked')
        (self.root / 'worktrees' / run).mkdir(parents=True)
        output = self.inspect('LOCAL-3')
        self.assertEqual(output,
                         'LOCAL-3 Backlog\nRole: builder\nPaths: third.txt\nDependencies: LOCAL-2\n'
                         f'Latest outcome: blocked\nRun: {run}\n'
                         f'Worktree: tresor-local/worktrees/{run} '
                         '(under Git common directory; present)\n')
        for value in (old, first, second, str(self.repo), 'private', 'secret', 'cost', 'prompt'):
            self.assertNotIn(value, output)

    def test_missing_dependency_from_committed_briefing_is_inspectable(self):
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=Test',
                        '-c', 'user.email=test@example.invalid', '-c', 'core.hooksPath=/dev/null',
                        'commit', '--allow-empty', '-qm', 'Fixture'], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        first = self.board.add('private-first', ['first.txt'])
        issue = self.board.add('private-title', ['second.txt'], [first])
        missing = 'private-missing-\x1b[31m-' + str(uuid4())
        self.store.save('UPDATE local_issue SET blockers=? WHERE issue=?',
                        json.dumps([first, missing]), issue)
        text, repo = briefing(self.repo)
        self.assertEqual(repo, self.repo.resolve())
        self.assertIn('Blocked: LOCAL-2', text)
        self.assertIn('Try next: Use inspect LOCAL-2 in this checkout.', text)
        output = self.inspect('LOCAL-2')
        self.assertIn('Dependencies: LOCAL-1, missing dependency\n', output)
        self.assertIn('Latest outcome: none\n', output)
        for value in (missing, first, issue, 'private', '\x1b', str(self.repo)):
            self.assertNotIn(value, text + output)

    def test_active_run_precedes_previous_result_and_missing_worktree(self):
        issue = self.board.add('private-title', ['alpha.txt'])
        previous = self.result(issue, 'failed')
        run = self.claims.acquire(issue, 'private-worker', 60)
        output = self.inspect('LOCAL-1')
        self.assertIn('Latest outcome: failed\n', output)
        self.assertIn(f'Run: {run}\n', output)
        self.assertIn(f'worktrees/{run} (under Git common directory; missing)', output)
        self.assertNotIn(previous, output)
        self.assertNotIn('private-worker', output)

    def test_unknown_reference_and_goal_are_rejected(self):
        for reference in ('LOCAL-999', 'LOCAL-0', self.board.goal):
            with self.subTest(reference=reference):
                output, error = StringIO(), StringIO()
                with redirect_stdout(output), redirect_stderr(error), self.assertRaises(SystemExit) as caught:
                    local.main(['--repo', str(self.repo), 'inspect', reference])
                self.assertEqual(caught.exception.code, 1)
                self.assertEqual(output.getvalue(), '')
                self.assertIn('Local command failed.', error.getvalue())


if __name__ == '__main__':
    unittest.main()
