"""Compact offline startup summary; never starts work or creates local state."""

from pathlib import Path
import re
from uuid import NAMESPACE_URL, uuid5

from floor import LocalData, Snapshot


PROJECT = str(uuid5(NAMESPACE_URL, 'tresor-local'))
MANIFESTS = (
    ('package.json', 'JavaScript/TypeScript'),
    ('pyproject.toml', 'Python'), ('requirements.txt', 'Python'), ('setup.py', 'Python'),
    ('Cargo.toml', 'Rust'), ('go.mod', 'Go'), ('Gemfile', 'Ruby'),
    ('pom.xml', 'Java'), ('build.gradle', 'JVM'), ('build.gradle.kts', 'JVM'),
    ('composer.json', 'PHP'), ('Package.swift', 'Swift'), ('mix.exs', 'Elixir'),
)
SAFE_ID = re.compile(r'LOCAL-[1-9][0-9]{0,18}')
LIMIT = 5


def _metadata(path):
    """Read only small Git pointer files, never repository configuration or hooks."""
    with path.open('rb') as stream:
        raw = stream.read(4097)
    if len(raw) > 4096 or b'\x00' in raw:
        raise ValueError('Invalid Git pointer.')
    return raw.decode('utf-8').rstrip('\r\n')


def _checkout(path):
    try:
        path = path.resolve(strict=True)
        if not path.is_dir():
            path = path.parent
        for repo in (path, *path.parents):
            marker = repo / '.git'
            if not marker.exists():
                continue
            gitdir = marker
            if marker.is_file():
                pointer = _metadata(marker)
                if not pointer.startswith('gitdir: '):
                    return None, None
                gitdir = repo / pointer[len('gitdir: '):]
            gitdir = gitdir.resolve(strict=True)
            if not gitdir.is_dir() or not (gitdir / 'HEAD').is_file():
                return None, None
            common = gitdir
            if (gitdir / 'commondir').is_file():
                common = (gitdir / _metadata(gitdir / 'commondir')).resolve(strict=True)
            if not common.is_dir() or not (common / 'HEAD').is_file():
                return None, None
            return repo, common
    except (OSError, ValueError, UnicodeError, RuntimeError):
        pass
    return None, None


def _stacks(repo):
    names = []
    for manifest, stack in MANIFESTS:
        try:
            present = (repo / manifest).is_file()
        except OSError:
            continue
        if present and stack not in names:
            names.append(stack)
    return ', '.join(names) or 'unknown'


def _items(ids):
    ids = list(dict.fromkeys(ids))
    return ', '.join(ids[:LIMIT]) + (f' (+{len(ids) - LIMIT} more)' if len(ids) > LIMIT else '')


def briefing(path: Path) -> tuple[str, Path | None]:
    """Return printable, privacy-preserving text and the resolved checkout root."""
    repo, common = _checkout(path)
    lines = ['Offline startup briefing (read-only)']
    if repo is None:
        lines += ['Repository: unavailable; select an existing Git checkout.',
                  'Likely stacks: unknown']
        snapshot = Snapshot(message='No checkout.')
    else:
        lines += ['Repository: Git checkout detected (path hidden).',
                  f'Likely stacks (manifest names only): {_stacks(repo)}']
        try:
            snapshot = LocalData(common / 'tresor-local', PROJECT).read()
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            snapshot = Snapshot(message='Local queue unavailable.')

    available = snapshot.token is not None and not snapshot.message
    rows = [row for row in snapshot.rows if isinstance(row.get('id'), str)
            and SAFE_ID.fullmatch(row['id'])] if available else []
    if not available:
        lines.append('Local queue: unavailable (not verified empty); watch pause unknown.')
    else:
        lines.append('Local queue: ' + ('snapshot' if rows else 'empty') +
                     ('; watch paused.' if snapshot.paused else '; pause marker absent (watch status unknown).'))

    blocked = [row for row in rows if row['waiting'] or row['id'] in snapshot.held
               or row['worker'] == 'Stale'
               or row['outcome'] in {'blocked', 'clarification_required', 'failed', 'verification_failed'}]
    blocked_ids = {row['id'] for row in blocked}
    now = [row['id'] for row in rows if row['state'] == 'In Progress']
    candidates = [row['id'] for row in rows if row['state'] == 'Todo' and row['paths'] > 0
                  and row['id'] not in blocked_ids]
    review = [row['id'] for row in rows if row['state'] == 'In Review']
    empty = 'none in local snapshot' if available else 'unknown'
    lines += [f'Now (board In Progress, not live processes): {_items(now) or empty}',
              f'Next (candidates, not authorization): {_items(candidates) or empty}',
              f'Blocked (dependencies/held/stale/outcomes): {_items(row["id"] for row in blocked) or empty}',
              f'Needs review (local board only): {_items(review) or empty}']
    if available:
        held = [row['id'] for row in rows if row['id'] in snapshot.held]
        stale = [row['id'] for row in rows if row['worker'] == 'Stale']
        lines.append(f'Held: {_items(held) or "none"}; stale claims: {_items(stale) or "none"}.')
    lines.append('Limits, processes, Linear, and review results: unknown (not verified offline).')
    lines.append('Explore: cupel-tresor demo; cupel-tresor preview')
    if rows:
        lines.append(f'Inspect: cupel-tresor inspect {rows[0]["id"]}')
    if repo is not None:
        lines.append("Add explicitly: cupel-tresor add 'Task' --path FILE")
    return '\n'.join(lines), repo
