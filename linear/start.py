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

    original = sys.argv[0]
    try:
        sys.argv[0] = 'cupel-tresor'
        return main(['--repo', str(repo), *arguments])
    finally:
        sys.argv[0] = original


def show_briefing(path):
    from briefing import briefing

    text, repo = briefing(path)
    print(text)
    return repo


def confirm_checkout(repo):
    from briefing import _checkout

    if repo is None:
        print('Select a Git checkout with --repo DIR, or choose the offline demo.')
        return None
    checkout, _ = _checkout(repo)
    if checkout is None or checkout != repo.resolve():
        print('Not a Git checkout. Select --repo DIR, or choose the offline demo.')
        return None
    print('Selected checkout:', ascii(str(checkout)))
    print('Confirm this is the checkout you intend to use before continuing.')
    return checkout


def start_session(repo):
    repo = confirm_checkout(repo)
    if repo is None:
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
    binary = str(Path(binary).resolve())
    if tresor:
        print('Starting Cupel in Tresor; AGENTS.md assigns Magnus as the default lead.', flush=True)
    else:
        print('Starting generic Cupel, not Tresor Magnus. Paste this scoped first prompt:')
        print(PLANNING, flush=True)
    return subprocess.run([binary], cwd=repo).returncode


def first_task(repo):
    repo = confirm_checkout(repo)
    if repo is None:
        return 1
    print('Create one local builder task in the shared queue.')
    print('WARNING: an existing watcher may pick up the task immediately and run workers.')
    print('Queue preview is not a dry run for running watchers; stop them first if needed.')
    title = input('Task title (blank cancels): ').strip()
    if not title:
        return 0
    if not title.isprintable():
        print('Use a title without terminal controls. Nothing created.')
        return 1
    path = input('One explicit repository-relative file or directory: ').strip()
    scope = PurePosixPath(path)
    if (not path or path == '.' or scope.is_absolute() or '..' in scope.parts
            or '.git' in path.lower().split('/') or str(scope) != path or not path.isprintable()):
        print('Use a specific repository-relative path without .. or .git. Nothing created.')
        return 1
    arguments = ['add', '--path=' + path, '--', title]
    print('Command:', ascii(shlex.join(['cupel-tresor', '--repo', str(repo), *arguments])))
    print('This writes private queue state under the Git common directory, not source files.')
    if input('Type CREATE to create this task, or Enter to cancel: ').strip() != 'CREATE':
        print('Cancelled. Nothing created.')
        return 0
    result = local(repo, arguments)
    if result:
        return result
    result = local(repo, ['preview'])
    print('Task created. An existing watcher may already be running it. Review with '
          'status/inspect; starting run requires --trust-local and an explicit '
          '--turn-limit. Review worktrees before accept.')
    return result


def guided(repo):
    print('\nCupel Tresor')
    if repo is None:
        print('No Git checkout selected. Use --repo DIR for project actions.')
        print('[d] Offline demo  [q] Quit (default)')
    else:
        session = 'Start Magnus in Tresor' if repo.resolve() == ROOT else 'Start Cupel planning in this checkout'
        print(f'[m] {session}')
        print('[p] Plan one local goal with Cupel')
        print('[d] Offline demo  [f] Local task floor  [t] Create a local task  [q] Quit (default)')
    choice = input('Choose: ').strip().lower()
    if choice in ('', 'q', 'quit'):
        return 0
    if choice == 'm':
        return start_session(repo)
    if choice == 'd':
        return command('demo', repo, [])
    if choice == 'f':
        if repo is None:
            print('No checkout selected. Choose the offline demo, or use --repo DIR.')
            return 1
        return local(repo, ['tui'])
    if choice == 't':
        return first_task(repo)
    if choice == 'p':
        return command('plan', repo, [])
    print('No action taken. Run cupel-tresor again to choose an option.')
    return 0


def command(verb, repo, arguments):
    if verb == 'plan':
        from local_plan import plan

        return plan(repo)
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
        prog='cupel-tresor',
        description='Read-only project briefing and guided local Tresor onboarding.',
        epilog='No command: briefing; offers choices only in an interactive terminal. '
               'Use --repo DIR before the command. Local run/watch require --trust-local '
               'and --turn-limit N. Discovery starts no workers or services. Existing '
               'watchers may dispatch new tasks.')
    parser.add_argument('--repo', type=Path, default=Path.cwd(), help='Checkout to inspect (default: current directory).')
    parser.add_argument('command', nargs='?', choices=('briefing', 'demo', 'plan', 'tui', *LOCAL))
    parser.add_argument('arguments', nargs=argparse.REMAINDER, help='Arguments for the local command; COMMAND --help for details.')
    args = parser.parse_args(argv)
    if args.command in (None, 'briefing', 'demo', 'plan') and args.arguments:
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
