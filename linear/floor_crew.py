"""Read normalized crew status from local Rex metadata."""

from collections import Counter
from datetime import datetime
import json
from os import environ
import re
import subprocess
import time


CREW = ('Ada', 'Lin', 'Ivy', 'Max', 'Kit', 'Jo')
BLOCK_ID = re.compile(r'block:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
STATES = dict(working='working', blocked='waiting', waiting='waiting', idle='idle', done='idle', offline='offline')


def _query(deadline, *args):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    return json.loads(subprocess.check_output(
        ['rex', '--autostart=false', '--timeout', '400ms', 'block', *args],
        stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=min(remaining, 0.5)))


def _state(data):
    records = data.get('records') if isinstance(data, dict) else None
    if not isinstance(records, list):
        return 'unknown'
    newest, state = None, 'unknown'
    for row in records:
        if not isinstance(row, dict) or row.get('app') != 'cupel' or row.get('effective_app', 'cupel') != 'cupel':
            continue
        try:
            stamp = datetime.fromisoformat(row['updated_at'])
        except (KeyError, TypeError, ValueError):
            return 'unknown'
        if stamp.tzinfo is None:
            return 'unknown'
        if newest is None or stamp > newest:
            newest = stamp
            value = row.get('state')
            state = STATES.get(value, 'unknown') if isinstance(value, str) else 'unknown'
        elif stamp == newest:
            state = 'unknown'
    return state


def read_crew():
    server = environ.get('REX_SERVER')
    if server and not server.startswith('unix:///'):
        return ()
    deadline = time.monotonic() + 1.5
    try:
        data = _query(deadline, 'ls', '--short=false', '--json')
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return ()
    rows = data.get('blocks') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return ()
    candidates = {name: [] for name in CREW}
    ids = Counter()
    for row in rows:
        if not isinstance(row, dict):
            continue
        block, label = row.get('block_id'), row.get('label')
        valid = isinstance(block, str) and BLOCK_ID.fullmatch(block)
        if valid:
            ids[block] += 1
        if not isinstance(label, str):
            continue
        label = label.casefold()
        matches = [name for name in CREW if label == name.lower() or label.startswith(name.lower() + '-')
                   or label.endswith('-' + name.lower())]
        for name in matches:
            candidates[name].append(block if valid and len(matches) == 1 else None)
    result = []
    for name, blocks in candidates.items():
        if len(blocks) != 1 or ids[blocks[0]] != 1:
            continue
        try:
            state = _state(_query(deadline, 'call', '-b', blocks[0], 'program_status'))
        except (OSError, subprocess.SubprocessError):
            state = 'offline'
        except (ValueError, RecursionError):
            state = 'unknown'
        result.append((name, state))
    return tuple(result)
