import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


CLI = Path(__file__).with_name('distribution.py')


class DistributionTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(TemporaryDirectory()))
        self.git('init', '-q', '--initial-branch=main')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), '-c', 'user.name=Fixture Author',
                                        '-c', 'user.email=fixture@example.invalid', '-c', 'commit.gpgsign=false',
                                        '-c', f'core.hooksPath={os.devnull}', *args], text=True,
                                       env={'PATH': os.defpath, 'GIT_CONFIG_NOSYSTEM': '1',
                                            'GIT_CONFIG_GLOBAL': os.devnull}, stderr=subprocess.PIPE).strip()

    def commit(self, path, subject='Fixture subject'):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('a') as file:
            file.write('fixture\n')
        self.git('add', '--', path)
        self.git('commit', '-qm', subject, '-m', 'Fixture body')
        return self.git('rev-parse', 'HEAD')[:12]

    def cli(self, *args):
        return subprocess.run([sys.executable, str(CLI), '--repo', str(self.repo), *args],
                              capture_output=True, text=True, timeout=10)

    def test_grouped_merge_free_range_is_private_bounded_and_read_only(self):
        base = self.commit('README.md')
        self.git('checkout', '-qb', 'side')
        bridge = self.commit('linear/linear_agent.py', 'feat(fixture-scope): Fixture subject')
        self.git('checkout', '-q', 'main')
        floors = [self.commit('linear/floor_view.py', 'Fix Fixture subject') for _ in range(2)]
        self.git('merge', '--no-ff', '-qm', 'Fixture merge', 'side')
        merge = self.git('rev-parse', 'HEAD')[:12]
        before = self.git('status', '--porcelain')

        result = self.cli('--since', base, '--until', 'main', '--limit', '3')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        for value in ('Review commits and diffs', '## Factory floor', 'Fixed terminal rendering',
                      '2 commits', '## Linear bridge and worker', 'Added bridge commands and service behavior', bridge):
            self.assertIn(value, result.stdout)
        self.assertEqual(result.stdout.count('Fixed terminal rendering'), 1)
        self.assertEqual(sum(floor in result.stdout for floor in floors), 1)
        for value in (base, merge, 'Fixture subject', 'Fixture body', 'Fixture Author', 'fixture@example.invalid',
                      'fixture-scope', 'linear/floor_view.py'):
            self.assertNotIn(value, result.stdout)
        limited = self.cli('--limit', '1')
        self.assertEqual(limited.returncode, 0)
        self.assertEqual(sum(line.startswith('- ') for line in limited.stdout.splitlines()), 1)
        self.assertIn('Show', limited.stdout)
        self.assertEqual(self.git('status', '--porcelain'), before)

    def test_empty_and_invalid_input_do_not_echo_arguments(self):
        empty = self.cli()
        self.assertEqual((empty.returncode, empty.stderr), (0, ''))
        self.assertIn('No non-merge commits', empty.stdout)
        for args in (('--until=--fixture-option',), ('--since', 'HEAD..HEAD'), ('--until', 'fixture-missing'),
                     ('--limit', '201'), ('--limit', 'fixture-invalid'), ('--lim', '2'), ('--fixture-flag',),
                     ('--repo', str(self.repo / 'fixture-missing'))):
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assertEqual((result.returncode, result.stdout), (2, ''))
                self.assertTrue(result.stderr)
                self.assertNotIn('fixture-', result.stderr)


if __name__ == '__main__':
    unittest.main()
