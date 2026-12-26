"""Compact offline startup summary; never starts work or creates local state."""

from pathlib import Path
import os
import re
import stat

from floor import LocalData, Snapshot
from local import PROJECT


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
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Nonregular Git metadata.')
        raw = os.read(fd, 4097)
    finally:
        os.close(fd)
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
            if not all((common / name).is_dir() for name in ('objects', 'refs')):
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
    for count in range(min(LIMIT, len(ids)), 0, -1):
        text = ', '.join(ids[:count])
        if count < len(ids):
            text += f' (+{len(ids) - count} more)'
        if len(text) <= 64:
            return text
    return ''


def _revision(repo, common):
    """Resolve only bounded pointer files; never invoke Git or load its config."""
    try:
        marker = repo / '.git'
        gitdir = marker if marker.is_dir() else repo / _metadata(marker)[len('gitdir: '):]
        head = _metadata(gitdir / 'HEAD')
        if head.startswith('ref: '):
            ref = head[5:]
            if not re.fullmatch(r'refs/[A-Za-z0-9_./-]+', ref) or any(
                    part in {'', '.', '..'} for part in ref.split('/')):
                return 'HEAD unknown'
            try:
                head = _metadata(common / ref)
            except FileNotFoundError:
                try:
                    packed = _metadata(common / 'packed-refs')
                except FileNotFoundError:
                    packed = ''
                head = next((line.split(' ')[0] for line in packed.splitlines()
                             if line.endswith(' ' + ref)), '')
                if not head:
                    return 'first commit needed before worker runs'
        if re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', head):
            return 'HEAD ' + head[:12]
    except (OSError, ValueError, UnicodeError, RuntimeError):
        pass
    return 'HEAD unknown'


def briefing(path: Path) -> tuple[str, Path | None]:
    """Return an offline summary without exposing checkout identity or writing state."""
    repo, common = _checkout(path)
    lines = ['Offline startup briefing (read-only)']
    snapshot = Snapshot()
    revision = ''
    if repo is None:
        lines += ['Repository: checkout missing.', 'Stacks: unknown']
        queue = 'unknown (checkout missing)'
        step = 'Use --repo DIR to select an existing Git checkout.'
    else:
        revision = _revision(repo, common)
        lines += [f'Repository: Git checkout; {revision}.',
                  f'Stacks: {_stacks(repo)[:64]}']
        try:
            root = common / 'tresor-local'
            try:
                root.lstat()
            except FileNotFoundError:
                queue = 'not initialized'
                step = 'Choose [t], then add a scoped task.'
            else:
                snapshot = LocalData(root, PROJECT).read(immutable=True)
                queue = 'unreadable or unsafe (not verified empty)'
                step = 'Check local state ownership, permissions and integrity.'
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            queue = 'unreadable or unsafe (not verified empty)'
            step = 'Check local state ownership, permissions and integrity.'

    available = snapshot.token is not None and not snapshot.message
    rows = [row for row in snapshot.rows if isinstance(row.get('id'), str)
            and SAFE_ID.fullmatch(row['id'])] if available else []
    if available:
        queue = ('snapshot' if rows else 'empty') + (
            '; watch paused' if snapshot.paused else '; watch status unknown')
        step = 'Choose [t], then add a scoped task.'
    lines.append(f'Local queue: {queue}.')

    blocked = [row for row in rows if row['waiting'] or row['id'] in snapshot.held
               or row['worker'] == 'Stale'
               or (row['state'] != 'Todo' and row['outcome'] in
                   {'blocked', 'clarification_required', 'failed', 'verification_failed'})]
    blocked_ids = {row['id'] for row in blocked}
    now = [row['id'] for row in rows if row['state'] == 'In Progress']
    candidates = [row['id'] for row in rows if row['state'] == 'Todo' and row['paths'] > 0
                  and row['id'] not in blocked_ids]
    review = [row['id'] for row in rows if row['state'] == 'In Review']
    for group in (review, [row['id'] for row in blocked], now, candidates):
        if group:
            step = f'Use inspect {group[0]} in this checkout.'
            break
    if revision == 'first commit needed before worker runs' and (
            available or queue == 'not initialized'):
        step = 'Create the first commit before running workers.'
    empty = 'none' if available else 'unknown'
    lines += [f'Now: {_items(now) or empty}',
              f'Next: {_items(candidates) or empty}',
              f'Blocked: {_items(row["id"] for row in blocked) or empty}',
              f'Needs review: {_items(review) or empty}']
    lines.append('Safety: external limits/processes unknown; no live checks or execution.')
    lines.append(f'Try next: {step}')
    return '\n'.join(lines), repo
