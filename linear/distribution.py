"""Draft release notes from local Git metadata, without copying commit text."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys


GROUPS = {
    'Factory floor': (
        ('terminal rendering', 'linear/floor_view.py'), ('floor controls and queue display', 'linear/floor.py'),
    ),
    'Local factory': (
        ('local commands', 'linear/local.py'), ('local queue storage', 'linear/local_board.py'),
        ('local worker execution', 'linear/local_runner.py'),
    ),
    'Factory scheduling and reporting': (
        ('patch verification', 'linear/factory_verify.py'), ('draft publication', 'linear/factory_publish.py'),
        ('private alerts', 'linear/factory_alerts.py'), ('board integration', 'linear/factory_board.py'),
        ('worker handoffs', 'linear/factory_final.py', 'linear/factory_outcome.py'),
        ('shift scheduling and reporting', 'linear/factory.py', ':(glob)linear/factory_*.py'),
    ),
    'Linear bridge and worker': (
        ('bridge commands and service behavior', 'linear/linear_agent.py'),
        ('isolated worker execution', 'linear/linear_agent_worker.py'),
        ('installation checks', 'linear/linear_preflight.py'),
    ),
    'Documentation': (('project documentation', ':(glob)**/*.md'),),
    'Tests and CI': (('automated checks', ':(glob)**/test_*.py', ':(glob).github/workflows/**'),),
    'Other changes': (('unclassified files',),),
}
ACTIONS = {
    b'add': 'Added', b'feat': 'Added', b'introduce': 'Added',
    b'fix': 'Fixed', b'correct': 'Fixed', b'prevent': 'Fixed',
    b'improve': 'Improved', b'harden': 'Improved', b'guard': 'Improved',
    b'remove': 'Removed', b'drop': 'Removed', b'revert': 'Reverted changes to',
    b'test': 'Tested', b'cover': 'Tested', b'docs': 'Documented', b'document': 'Documented',
}
REF = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}(?:[~^][0-9]{0,4}){0,3}')
OID = re.compile(r'[0-9a-f]{40}(?:[0-9a-f]{24})?')
ENV = {'PATH': os.defpath, 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
       'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_OPTIONAL_LOCKS': '0', 'GIT_NO_LAZY_FETCH': '1',
       'GIT_ALLOW_PROTOCOL': ''}


class DraftError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'Invalid arguments. Use --help for supported options.\n')


def git(repo, *args, data=b''):
    return subprocess.run(['git', '--no-pager', '-c', 'log.showSignature=false', '-C', os.fspath(repo), *args],
                          input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=ENV, timeout=10)


def hashes(result):
    values = result.stdout.decode('ascii').splitlines()
    if result.returncode or not all(OID.fullmatch(value) for value in values):
        raise DraftError('Could not read local Git history.')
    return values


def resolve(repo, ref):
    if not REF.fullmatch(ref) or '..' in ref:
        raise DraftError('Expected a local commit reference.')
    result = git(repo, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}')
    if result.returncode:
        if ref == 'HEAD' and git(repo, 'symbolic-ref', '-q', 'HEAD').returncode == 0:
            if not hashes(git(repo, 'rev-list', '--all', '--max-count=1')):
                return None
        raise DraftError('Could not resolve a local commit reference.')
    values = hashes(result)
    if len(values) != 1:
        raise DraftError('Could not resolve a local commit reference.')
    return values[0]


def actions(repo, commits):
    result = git(repo, 'log', '--no-walk=unsorted', '--format=%H%x00%s', '--stdin', '--',
                 data=('\n'.join(commits) + '\n').encode('ascii'))
    found = {}
    for line in result.stdout.split(b'\n'):
        if not line:
            continue
        oid, _, subject = line.partition(b'\0')
        commit = oid.decode('ascii')
        if commit not in commits or commit in found:
            raise DraftError('Could not read local Git history.')
        verb = re.match(rb'([a-z]+)(?=[ :(!]|$)', subject.lower())
        found[commit] = ACTIONS.get(verb[1] if verb else b'', 'Updated')
    if result.returncode or len(found) != len(commits):
        raise DraftError('Could not read local Git history.')
    return found


def draft(repo, since=None, until='HEAD', limit=30):
    if type(limit) is not int or not 1 <= limit <= 200:
        raise DraftError('Use a limit from 1 to 200.')
    if git(repo, 'rev-parse', '--git-dir').returncode:
        raise DraftError('Expected a local Git repository.')
    start = resolve(repo, since) if since is not None else None
    end = resolve(repo, until)
    if since is not None and not start:
        raise DraftError('The starting reference has no commit.')
    revision = [end] + (['^' + start] if start else []) if end else []
    commits = hashes(git(repo, 'rev-list', '--no-merges', f'--max-count={limit + 1}', *revision, '--')) if end else []
    lines = ['# Changelog draft', '', 'Review commits and diffs before publishing. '
             'Labels are inferred from commit verbs and primary components, not verified release claims.']
    if not commits:
        return '\n'.join([*lines, '', 'No non-merge commits in this range.'])
    chosen = commits[:limit]
    kinds = actions(repo, chosen)
    remaining = set(chosen)
    for group, components in GROUPS.items():
        if not remaining:
            break
        bullets = []
        for component, *paths in components:
            if not remaining:
                break
            data = ('\n'.join(commit for commit in chosen if commit in remaining) + '\n').encode('ascii')
            matched = set(hashes(git(repo, 'log', '--no-walk=unsorted', '--format=%H', '--no-ext-diff',
                                     '--no-textconv', '--stdin', '--', *paths, data=data))) if paths else remaining
            by_action = {}
            for commit in chosen:
                if commit in remaining and commit in matched:
                    by_action.setdefault(kinds[commit], []).append(commit)
            for action, entries in by_action.items():
                ref = '`' + entries[0][:12] + '`'
                evidence = f'{len(entries)} commits; latest {ref}' if len(entries) > 1 else ref
                bullets.append(f'- {action} {component} ({evidence}).')
                remaining.difference_update(entries)
        if bullets:
            lines.extend(('', f'## {group}', '', *bullets))
    if len(commits) > limit:
        lines.extend(('', f'Showing the latest {limit} non-merge commits.'))
    return '\n'.join(lines)


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--repo', type=Path, default=Path('.'), help='local repository directory (default: current directory)')
    parser.add_argument('--since', help='exclude this commit and its ancestors')
    parser.add_argument('--until', default='HEAD', help='include history ending at this commit (default: HEAD)')
    parser.add_argument('--limit', type=int, default=30, help='maximum entries, 1 to 200 (default: 30)')
    args = parser.parse_args(argv)
    try:
        print(draft(args.repo, args.since, args.until, args.limit))
    except DraftError as error:
        print(error, file=sys.stderr)
        return 2
    except (OSError, ValueError, subprocess.SubprocessError):
        print('Could not read local Git history.', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
