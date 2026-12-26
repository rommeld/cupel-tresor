"""Opt-in, read-only observations of durable scheduler limits; never authorization."""

from contextlib import closing
from dataclasses import dataclass
import math
import os
from pathlib import Path
import sqlite3
import stat
import time
from uuid import UUID

from factory import bounded


@dataclass(frozen=True)
class LimitSnapshot:
    pause: str = 'unknown'
    records: str = 'unknown'
    authorization: str = 'unknown'
    reservations: str = 'unknown'
    slots: str = 'unknown'
    spent: int | None = None

    def summary(self):
        return (f'Pause: {self.pause}. Reservations: {self.reservations}. '
                f'Worker slots: {self.slots}. No confirmed authorization; nothing started.')


def _signature(path, *, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or info.st_uid != os.getuid()
            or directory and info.st_mode & 0o077):
        raise ValueError('Unsafe state.')
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _pause(root, project):
    try:
        return _signature(root / f'{project}.paused')
    except FileNotFoundError:
        return None


def _checkpoint(path):
    # Like immutable floor startup reads, refuse WAL rather than read stale main
    # pages or acquire SQLite shared-memory read marks. Never recover a journal.
    if any(os.path.lexists(str(path) + suffix) for suffix in ('-wal', '-journal')):
        raise ValueError('State is not idle.')
    return _signature(path)


def inspect_limits(root=None, project=None, *, options=None, now=None, database='local.sqlite3'):
    """Observe an explicitly supplied state directory and current scheduler options.

    No discovery, config/credential loading, migrations, lease acquisition, spend,
    reconciliation, or dispatch. Defaults perform no IO. ``database`` may select
    ``bridge.sqlite3`` without reading its installation/token records. Options are
    caller-supplied configuration, NOT persisted approval. The existing CLI trust
    confirmation is not durable, so authorization always remains unknown.

    Availability is only a capacity observation, never task eligibility or a grant.
    The scheduler must recheck all conditions before reserving work. No monetary
    estimate is accepted as a limit or retained for rendering.
    """
    if root is None or project is None:
        return LimitSnapshot()
    pause = 'unknown'
    try:
        if (not isinstance(project, str) or str(UUID(project)) != project
                or database not in ('local.sqlite3', 'bridge.sqlite3')):
            return LimitSnapshot()
        root = Path(root).absolute()
        root_token = _signature(root, directory=True)
        marker = _pause(root, project)
        pause = 'paused' if marker is not None else 'not paused'
        path = root / database
        before = _checkpoint(path)
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=0)) as db:
            db.execute('PRAGMA temp_store=MEMORY')
            db.execute('BEGIN')
            row = db.execute('SELECT spent FROM factory_budget WHERE project=?', (project,)).fetchone()
            spent = row[0] if row is not None else 0  # Claims.spent() semantics.
            if type(spent) is not int or spent < 0:
                raise ValueError('Invalid reservation count.')
            # Shift.queue(): exclude lead, expired claims and all finalization
            # intents (both pending and conflict) from worker slot occupancy.
            claims = db.execute('SELECT issue, expires FROM factory_claim WHERE project=?', (project,)).fetchall()
            finals = {row[0] for row in db.execute('SELECT issue FROM factory_final WHERE project=?', (project,))}
        clock = time.time() if now is None else now
        if not math.isfinite(clock) or any(type(expires) not in (int, float) or not math.isfinite(expires)
                                         for _, expires in claims):
            raise ValueError('Invalid lease clock.')
        if (before != _checkpoint(path) or root_token != _signature(root, directory=True)
                or marker != _pause(root, project)):
            return LimitSnapshot()
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return LimitSnapshot(pause=pause)

    reservations = slots = 'unknown'
    if isinstance(options, dict):
        try:
            limit = bounded(options['turn_limit'], 0, 1000000)
            mode = options.get('mode', 'read')
            if mode not in ('read', 'patch'):
                raise ValueError('Unknown mode.')
            # Shift.turns reserves builder + reviewer together for patch mode.
            reservations = 'exhausted' if limit - spent < (2 if mode == 'patch' else 1) else 'available'
        except (KeyError, ValueError):
            pass
        try:
            workers = bounded(options['workers'], 1, 10)
            active = {issue for issue, expires in claims if issue != 'lead' and issue not in finals and expires > clock}
            slots = 'no worker slots' if workers - len(active) <= 0 else 'available'
        except (KeyError, ValueError):
            pass
    return LimitSnapshot(pause=pause, records='observed', reservations=reservations, slots=slots, spent=spent)
