"""One trusted, human-approved local planning response; no live board access."""

import asyncio
import json
from pathlib import Path
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile

from briefing import _checkout
from factory_plan import parse_plan, plan_prompt
from linear_agent_worker import WorkerError
from local import PROJECT, REPO, Store, checkout, private_root
from local_board import LocalBoard, validate_plan_context
from local_runner import trajectory_answer, turn


MILESTONE = '00000000-0000-0000-0000-000000000001'
MAX_GOAL = 4000


def destination(path):
    repo, common = _checkout(path)
    if repo is None or checkout(repo) != (repo, common):
        raise ValueError('Select a Git checkout.')
    identities = tuple((p.stat().st_dev, p.stat().st_ino) for p in (repo, common))
    return repo, common, identities


def unchanged(path, expected):
    if destination(path) != expected or destination(expected[0]) != expected:
        raise ValueError('Checkout or Git common destination changed.')


def plan(path):
    try:
        return _plan(path)
    except EOFError:
        print('\nCancelled. No plan enqueued.')
        return 0
    except (WorkerError, OSError, ValueError, KeyError, IndexError, TypeError,
            RuntimeError, subprocess.SubprocessError, sqlite3.Error):
        print('Local planning failed or checkout changed. No plan enqueued. '
              'Private planner/tool details were not printed.')
        return 1


def _plan(path):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print('Local planning requires an interactive terminal for both input and output.')
        return 1
    if path is None:
        raise ValueError('No checkout selected.')
    selected = destination(path)
    repo, common, _ = selected
    print('Selected canonical checkout:', ascii(str(repo)))
    print('Git common destination:', ascii(str(common)))
    print('Plan one local goal with an explicitly assigned Cupel planner, not the lead.')
    print('WARNING: one Cupel model response can execute unsandboxed commands and use your '
          'configured model. Trust this checkout, its instructions, Cupel and model configuration.')
    print('No Linear or private board input. Planning requests no edits, delegation or workers; '
          'this is not a sandbox.')
    if input('Type TRUST to allow one planning response, or Enter to cancel: ').strip() != 'TRUST':
        print('Cancelled. No planner started or plan enqueued.')
        return 0
    unchanged(path, selected)
    goal = input('Local goal (blank cancels): ').strip()
    if not goal:
        print('Cancelled. No planner started or plan enqueued.')
        return 0
    if len(goal) > MAX_GOAL or not goal.isprintable():
        print(f'Use a single-line goal of at most {MAX_GOAL} printable characters. Nothing enqueued.')
        return 1
    goal.encode('utf-8')
    unchanged(path, selected)
    binary = shutil.which('cupel')
    if binary is None:
        print('Cupel CLI not found. Install/configure Cupel separately, then retry.')
        return 1
    binary = str(Path(binary).resolve())
    prompt = (
        'You are an explicitly assigned local planner for one local Magnus goal, not the lead. '
        'Do not spawn or delegate to agents. Do not use Linear, live services, external boards, '
        'or publish anything. Do not edit files or use tools to edit or delegate. '
        'Read-only repository inspection is permitted. Return one final planning response.\n'
        + plan_prompt(goal, REPO, [], [MILESTONE]))
    with tempfile.TemporaryDirectory(prefix='tresor-plan-') as scratch:
        trajectory = Path(scratch) / 'plan.json'
        asyncio.run(turn(binary, repo, trajectory, prompt, lambda: False))
        answer = trajectory_answer(trajectory, max_answer=128000)
        tasks = parse_plan(answer, REPO, [MILESTONE])
        # JSON permits lone surrogates; SQLite and worker prompts require UTF-8.
        json.dumps(tasks, ensure_ascii=False).encode('utf-8')
    unchanged(path, selected)
    if not tasks:
        print('Planner proposed no new tasks. Nothing enqueued.')
        return 0
    for number, task in enumerate(tasks, 1):
        validate_plan_context(goal, task, number=number)
    print('Validated proposal (complete JSON; terminal controls escaped):')
    print(json.dumps({'goal': goal, 'repo': REPO, 'tasks': tasks}, ensure_ascii=True, indent=2))
    print('WARNING: an existing watcher can dispatch immediately after approval.')
    print('Approval writes private queue state under the Git common destination shown above. '
          'Stop existing watchers first if needed. No worker is started by this command.')
    approval = 'APPROVE ' + secrets.token_hex(3)
    if input(f'Type {approval} to enqueue exactly this plan, or Enter to cancel: ').strip() != approval:
        print('Cancelled. No plan enqueued.')
        return 0
    unchanged(path, selected)
    root = private_root(common)
    store = Store(root / 'local.sqlite3')
    references = LocalBoard(store, PROJECT).add_plan(goal, tasks)
    print('Plan enqueued; an existing watcher may already be running tasks.')
    for key, reference in references.items():
        print(ascii(key), '->', ascii(reference))
    prefix = ['cupel-tresor', '--repo', str(repo)]
    print('Preview:', ascii(shlex.join([*prefix, 'preview'])))
    print('To run later, review run --help and choose an explicit cumulative --turn-limit '
          'with --trust-local. This command never starts workers.')
    print('Inspect tasks and worktrees before accepting changes.')
    return 0
