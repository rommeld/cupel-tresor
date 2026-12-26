"""Guided local Tresor onboarding. Discovery never starts workers."""

import argparse
from pathlib import Path, PurePosixPath
import shlex
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
LOCAL = ('add', 'preview', 'status', 'inspect', 'pause', 'resume', 'retry', 'accept', 'run', 'watch')
PLANNING = (
    'Act only as a scoped planning assistant for this trusted checkout. Read its project '
    'instructions and give a read-only project briefing and proposed first task. Do not '
    'edit files, dispatch workers, access services, or infer authorization. Ask before any action.'
)


def local(repo, arguments):
    from local import main

    return main(['--repo', str(repo), *arguments])


def show_briefing(path):
    from briefing import briefing

    text, repo = briefing(path)
    print(text)
    return repo


def start_session(repo):
    if repo is None:
        print('Select a Git checkout with --repo DIR before starting a session.')
        return 1
    tresor = repo.resolve() == ROOT
    print('Cupel can execute unsandboxed commands and use your configured model/services.')
    print('Trust the checkout, its instructions, local Cupel and model configuration first.')
    if input('Type TRUST to start an interactive session, or Enter to cancel: ').strip() != 'TRUST':
        print('Cancelled. No session started.')
        return 0
    binary = shutil.which('cupel')
    if binary is None:
        print('Cupel CLI not found. Install/configure Cupel separately, then retry from this terminal.')
        return 1
    if tresor:
        print('Starting Cupel in Tresor; AGENTS.md assigns Magnus as the default lead.', flush=True)
    else:
        print('Starting generic Cupel, not Tresor Magnus. Paste this scoped first prompt:')
        print(PLANNING, flush=True)
    return subprocess.run([binary], cwd=repo).returncode


def first_task(repo):
    if repo is None:
        print('Select a Git checkout with --repo DIR before creating a local task.')
        return 1
    print('Create one local builder task; no model, dispatch or network call will run.')
    title = input('Task title (blank cancels): ').strip()
    if not title:
        return 0
    path = input('One explicit repository-relative file or directory: ').strip()
    scope = PurePosixPath(path)
    if (not path or path == '.' or scope.is_absolute() or '..' in scope.parts
            or '.git' in path.lower().split('/') or str(scope) != path or '\0' in path):
        print('Use a specific repository-relative path without .. or .git. Nothing created.')
        return 1
    arguments = ['add', title, '--path', path]
    print('Preview:', shlex.join(['cupel-tresor', '--repo', str(repo), *arguments]))
    print('This writes private queue state under the Git common directory, not source files.')
    if input('Type CREATE to create this task, or Enter to cancel: ').strip() != 'CREATE':
        print('Cancelled. Nothing created.')
        return 0
    result = local(repo, arguments)
    if result:
        return result
    result = local(repo, ['preview'])
    print('Task created, not dispatched. Review with status/inspect; run requires '
          '--trust-local and an explicit --turn-limit. Review worktrees before accept.')
    return result


def guided(repo):
    print('\n[m] Start Magnus / scoped Cupel planning  [d] Offline demo  [f] Floor')
    print('[t] First local task  [q] Quit (default)')
    choice = input('Choose: ').strip().lower()
    if choice in ('', 'q', 'quit'):
        return 0
    if choice == 'm':
        return start_session(repo)
    if choice == 'd':
        return command('demo', repo, [])
    if choice == 'f':
        return local(repo or Path.cwd(), ['tui'])
    if choice == 't':
        return first_task(repo)
    print('No action taken. Run cupel-tresor again to choose an option.')
    return 0


def command(verb, repo, arguments):
    if verb == 'demo':
        import asyncio
        from demo import demo

        asyncio.run(demo())
        return 0
    return local(repo, [verb, *arguments])


def main(argv=None):
    if sys.version_info < (3, 11):
        print('Tresor requires Python 3.11 or newer. Run with a supported python3.', file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(
        description='Read-only project briefing and guided local Tresor onboarding.',
        epilog='No command: briefing; offers choices only in an interactive terminal. '
               'Use --repo DIR before the command. Local run/watch require --trust-local '
               'and --turn-limit N. No automatic dispatch or network access.')
    parser.add_argument('--repo', type=Path, default=Path.cwd(), help='Checkout to inspect (default: current directory).')
    parser.add_argument('command', nargs='?', choices=('briefing', 'demo', 'tui', *LOCAL))
    parser.add_argument('arguments', nargs=argparse.REMAINDER, help='Arguments for the local command; COMMAND --help for details.')
    args = parser.parse_args(argv)
    if args.command in (None, 'briefing', 'demo') and args.arguments:
        parser.error('This command takes no additional arguments.')
    try:
        if args.command in (None, 'briefing'):
            repo = show_briefing(args.repo)
            if args.command is None and sys.stdin.isatty() and sys.stdout.isatty():
                return guided(repo)
            return 0
        return command(args.command, args.repo, args.arguments)
    except EOFError:
        print('\nCancelled. No further action taken.')
        return 0
    except KeyboardInterrupt:
        print('\nStopped. Inspect any local session/task state before retrying.')
        return 130
    except ImportError:
        print('Tresor component unavailable. Use a complete checkout with linear/briefing.py '
              'and Python 3.11+.', file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print('Unable to complete the local command. Check --repo DIR and local prerequisites; '
              'retry with COMMAND --help. Private error details were not printed.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    raise SystemExit(main())
