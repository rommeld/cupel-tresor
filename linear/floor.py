"""Read-only local queue browser with an explicit watcher pause control."""

from contextlib import closing, suppress
from dataclasses import dataclass, field
from functools import cached_property
import json
import math
import os
import re
import sqlite3
import stat
import sys
import time

from local_board import STATES


OUTCOMES = {'completed', 'blocked', 'clarification_required', 'failed', 'verification_failed'}
FILTERS = ('All', 'Todo', 'Active', 'Waiting', 'Review', 'Done')
STATE_FILTERS = dict(Todo='Todo', Active='In Progress', Waiting='Backlog', Review='In Review', Done='Done')
WORKER = re.compile(r'worker-([1-9]|10)')
RUN = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


@dataclass
class Snapshot:
    rows: list = field(default_factory=list)
    token: tuple | None = None
    message: str = ''
    held: frozenset = frozenset()

    @property
    def paused(self):
        return self.token is not None and self.token[1] is not None


class LocalData:
    def __init__(self, root, project):
        self.root = root
        self.db = root / 'local.sqlite3' if root is not None else None
        self.flag = root / f'{project}.paused' if root is not None else None
        self.project = project

    def token(self):
        root = self.root.lstat()
        db = self.db.lstat()
        if (not stat.S_ISDIR(root.st_mode) or root.st_uid != os.getuid() or root.st_mode & 0o077
                or not stat.S_ISREG(db.st_mode) or db.st_uid != os.getuid()):
            raise ValueError('Unsafe local state.')
        try:
            flag = self.flag.lstat()
        except FileNotFoundError:
            marker = None
        else:
            if not stat.S_ISREG(flag.st_mode) or flag.st_uid != os.getuid():
                raise ValueError('Unsafe pause marker.')
            marker = (flag.st_dev, flag.st_ino, flag.st_mtime_ns, flag.st_ctime_ns)
        return ((root.st_dev, root.st_ino, db.st_dev, db.st_ino), marker)

    def read(self):
        if self.db is None:
            return Snapshot(message='No local queue.')
        try:
            token = self.token()
            wal = self.db.with_name(self.db.name + '-wal')
            idle = not wal.exists()
            if not idle and not self.db.with_name(self.db.name + '-shm').is_file():
                return Snapshot(message='Local queue unavailable.')
            before = self.db.stat().st_mtime_ns
            uri = self.db.as_uri() + '?mode=ro' + ('&immutable=1' if idle else '')
            with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
                db.execute('BEGIN')
                rows, held = self.rows(db)
            if idle and (wal.exists() or before != self.db.stat().st_mtime_ns):
                return Snapshot(message='Local queue changed. Retrying.')
            if self.token() != token:
                return Snapshot(message='Local queue changed. Retrying.')
            return Snapshot(rows, token, held=held)
        except FileNotFoundError:
            return Snapshot(message='No local queue.')
        except (OSError, ValueError, sqlite3.Error, RecursionError):
            return Snapshot(message='Local queue unavailable.')

    def rows(self, db):
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'local_issue' not in tables:
            return [], frozenset()
        records = list(db.execute('''SELECT issue, number, state, blockers,
                                    CASE WHEN json_valid(paths) THEN json_array_length(paths) ELSE 0 END
                                    FROM local_issue WHERE project=? AND number>0 ORDER BY number''', (self.project,)))
        ids = {issue: f'LOCAL-{n}' for issue, n, *_ in records if type(n) is int and n > 0}
        states = {issue: state for issue, _, state, *_ in records}
        claims = {}
        if 'factory_claim' in tables:
            claims = {issue: (run, worker, expires) for issue, run, worker, expires in db.execute(
                'SELECT issue, run, worker, expires FROM factory_claim WHERE project=?', (self.project,))}
        unsettled = set()
        if 'factory_final' in tables:
            unsettled = {issue for issue, in db.execute(
                'SELECT issue FROM factory_final WHERE project=?', (self.project,))}
        occupied = claims.keys() | unsettled
        held = set()
        results = {}
        if 'factory_result' in tables:
            results = {issue: (run, outcome) for issue, run, outcome in db.execute('''
                SELECT issue, run, outcome FROM factory_result WHERE project=? AND repo='local/repo'
                AND goal=(SELECT issue FROM local_issue WHERE project=? AND number=0)
                AND rowid IN (SELECT max(rowid) FROM factory_result WHERE project=? AND repo='local/repo'
                  AND goal=(SELECT issue FROM local_issue WHERE project=? AND number=0) GROUP BY issue)''',
                (self.project,) * 4)}
        now = time.time()
        rows = []
        for issue, _, state, raw, count in records:
            if issue not in ids or state not in STATES:
                continue
            blockers = json.loads(raw)
            if not isinstance(blockers, list) or not all(isinstance(dep, str) for dep in blockers):
                raise ValueError('Invalid dependencies.')
            deps = [dep for dep in blockers if dep in ids]
            if len(deps) != len(blockers):
                held.add(ids[issue])
            run, outcome = results.get(issue, ('', ''))
            label = ''
            if issue in claims:
                run, worker, expires = claims[issue]
                match = WORKER.fullmatch(worker) if isinstance(worker, str) else None
                if (issue not in unsettled and isinstance(run, str) and RUN.fullmatch(run)
                        and isinstance(expires, (int, float)) and math.isfinite(expires)):
                    label = 'Stale' if expires <= now else f'Worker-{match[1]}' if match else ''
            if issue in occupied and not (state == 'In Progress' and label.startswith('Worker-')):
                held.add(ids[issue])
            tree = False
            if isinstance(run, str) and RUN.fullmatch(run):
                with suppress(FileNotFoundError):
                    tree = stat.S_ISDIR((self.root / 'worktrees' / run).lstat().st_mode)
            rows.append(dict(id=ids[issue], state=state, worker=label, deps=[ids[d] for d in deps],
                             waiting=[ids[d] for d in deps if states[d] != 'Done' or d in occupied], paths=count or 0,
                             outcome=outcome if outcome in OUTCOMES else '', tree=tree))
        return rows, frozenset(held)

    def toggle(self, expected):
        try:
            if expected is None or self.token() != expected:
                return 'Pause state changed. Try again.'
            if expected[1] is not None:
                self.flag.unlink()
                return 'Watch resumed.'
            fd = os.open(self.flag, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            return 'Watch paused.'
        except (OSError, ValueError):
            return 'Pause state changed or is unavailable.'


def demo_rows(tick):
    phase = (tick // 12) % 4
    tasks = [('In Progress', 'Worker-1', ()), ('In Progress', 'Worker-2', ()),
             ('In Review', '', ()), ('Backlog', '', (1, 3)), ('Done', '', ()), ('Todo', '', (5,)),
             (('Todo', 'In Progress', 'In Review', 'Done')[phase], 'Worker-3' if phase == 1 else '', ())]
    return [dict(id=f'LOCAL-{i}', state=state, worker=worker, deps=[f'LOCAL-{dep}' for dep in deps],
                 waiting=[f'LOCAL-{dep}' for dep in deps if tasks[dep - 1][0] != 'Done'], paths=1 + i % 3,
                 outcome='completed' if state in ('Done', 'In Review') else '',
                 tree=state in ('In Progress', 'In Review', 'Done'))
            for i, (state, worker, deps) in enumerate(tasks, 1)]


class Controller:
    def __init__(self, make_source, demo=False):
        self.make_source, self.demo = make_source, demo
        self.snapshot = Snapshot()
        self.selected = self.filter = self.tick = 0
        self.frozen = self.detail = self.help = False
        self.pending = None
        self.message = ''
        self.rows = []

    @cached_property
    def source(self):
        return self.make_source()

    @property
    def running(self):
        return (self.demo or self.snapshot.token is not None) and any(
            row['state'] == 'In Progress' and row['worker'].startswith('Worker-') for row in self.all_rows)

    @property
    def confirmation(self):
        return ('Resume' if self.snapshot.paused else 'Pause') + ' watch? y confirms.'

    @property
    def display_message(self):
        return self.message if self.pending is not None else self.snapshot.message or self.message

    def switch_mode(self):
        self.demo = not self.demo
        self.pending = None
        self.detail = self.help = False
        self.message = ''
        self.rows = []
        self.selected = self.filter = self.tick = 0
        self.update(Snapshot() if self.demo else self.source.read())

    def update(self, snapshot):
        if snapshot.message in ('Local queue changed. Retrying.', 'Local queue unavailable.'):
            snapshot.rows = self.snapshot.rows
            snapshot.held = self.snapshot.held
        self.snapshot = snapshot
        self.select_rows()
        if self.pending is not None and snapshot.token != self.pending:
            self.pending = None
            self.message = 'Pause state changed. Try again.'

    def select_rows(self):
        picked = self.rows[self.selected]['id'] if self.rows else None
        name = FILTERS[self.filter]
        self.all_rows = demo_rows(self.tick) if self.demo else self.snapshot.rows
        self.rows = [row for row in self.all_rows if name == 'All' or
                     row['state'] == STATE_FILTERS.get(name) or
                     (name == 'Waiting' and (row['waiting'] or row['id'] in self.snapshot.held))]
        self.selected = next((i for i, row in enumerate(self.rows) if row['id'] == picked),
                             min(self.selected, max(0, len(self.rows) - 1)))
        if picked is not None and (not self.rows or self.rows[self.selected]['id'] != picked):
            self.detail = False

    def frame(self):
        if not self.frozen:
            self.tick += 1
            if self.demo:
                self.select_rows()

    def key(self, key, *, can_confirm=False):
        if key == 'q':
            return False
        if key == '\x1b':
            self.pending = None
            self.help = self.detail = False
            self.message = ''
        elif self.pending is not None:
            if key == 'y' and not self.demo and can_confirm:
                expected, self.pending = self.pending, None
                self.message = self.source.toggle(expected)
                self.update(self.source.read())
            else:
                self.message = 'Pause change canceled.'
            self.pending = None
        elif key == '?':
            self.help = not self.help
        elif key == 'd':
            self.switch_mode()
        elif self.help:
            return True
        elif key == '\t':
            self.filter = (self.filter + 1) % len(FILTERS)
            self.select_rows()
        elif key in ('j', 'k', 'down', 'up'):
            offset = 1 if key in ('j', 'down') else -1
            self.selected = max(0, min(self.selected + offset, len(self.rows) - 1))
        elif key in ('\n', '\r', 'enter') and self.rows:
            self.detail = not self.detail
        elif key == ' ':
            self.frozen = not self.frozen
        elif key == 'p':
            if self.demo or self.snapshot.token is None:
                self.message = 'Pause control unavailable.'
            elif not can_confirm:
                self.message = 'Window too small to confirm.'
            else:
                self.pending = self.snapshot.token
                self.message = self.confirmation
        return True


def plain(controller):
    print(('DEMO | Simulated shift' if controller.demo else 'Local factory floor') +
          (' | Paused' if controller.snapshot.paused else ''))
    if controller.snapshot.message:
        print(controller.snapshot.message)
    for row in controller.rows:
        print(' '.join(filter(None, (row['id'], row['state'], row['worker']))))


def terminal(screen, controller, curses, render):
    with suppress(curses.error):
        curses.curs_set(0)
    screen.timeout(250)
    styles = dict(normal=0, dim=0, heading=curses.A_BOLD, highlight=curses.A_REVERSE,
                  accent=curses.A_BOLD, good=0, warn=curses.A_BOLD, bad=curses.A_BOLD)
    if 'NO_COLOR' not in os.environ and curses.has_colors():
        for index, (key, color) in enumerate((('accent', curses.COLOR_CYAN), ('good', curses.COLOR_GREEN),
                                               ('warn', curses.COLOR_YELLOW), ('bad', curses.COLOR_RED)), 1):
            with suppress(curses.error):
                curses.init_pair(index, color, curses.COLOR_BLACK)
                styles[key] |= curses.color_pair(index)
    keys = {curses.KEY_UP: 'up', curses.KEY_DOWN: 'down', curses.KEY_ENTER: 'enter'}
    refreshed = animated = time.monotonic()
    while True:
        now = time.monotonic()
        if not controller.demo and now - refreshed >= 2:
            controller.update(controller.source.read())
            refreshed = now
        if now - animated >= 0.25:
            controller.frame()
            animated = now
        height, width = screen.getmaxyx()
        fits = height >= 1 and len(controller.confirmation) < width
        if controller.pending is not None and not fits:
            controller.pending = None
            controller.message = 'Window too small to confirm.'
        if controller.help:
            label = 'DEMO' if controller.demo else 'LOCAL'
            lines = [[(line, 'normal')] for line in (f'{label} | Factory floor help', 'Arrows/j/k: move',
                     'Enter: toggle details | Esc: back', 'Tab: filter | Space: freeze',
                     'Todo shows board state, not dispatch.', 'Waiting: Backlog, unmet prerequisites,',
                     'or unreconciled claims and results.',
                     'p then y: pause/resume watch (LOCAL only)', 'd: switch LOCAL / DEMO', '? or Esc: close help | q: quit')]
        else:
            lines = render(max(0, width - 1), height, controller.rows, controller.selected, controller.snapshot.paused,
                           controller.tick, demo=controller.demo, detail=controller.detail,
                           filter_name=FILTERS[controller.filter],
                           message=controller.display_message if controller.pending is None else '',
                           running=controller.running)
        screen.erase()
        for y, line in enumerate(lines[:height]):
            x = 0
            for text, style in line:
                if x >= width - 1:
                    break
                with suppress(curses.error):
                    screen.addnstr(y, x, text, width - x - 1, styles.get(style, 0))
                    _, x = screen.getyx()
        shown = False
        if controller.pending is not None:
            with suppress(curses.error):
                screen.addnstr(0, 0, controller.confirmation.ljust(width - 1), width - 1, styles['highlight'])
                shown = True
        screen.refresh()
        try:
            key = screen.get_wch()
        except curses.error:
            key = None
        resized = key == curses.KEY_RESIZE or screen.getmaxyx() != (height, width)
        if resized and controller.pending is not None:
            controller.pending = None
            controller.message = 'Window changed. Try again.'
        can_confirm = not resized and (shown if controller.pending is not None else fits)
        if key is not None and key != curses.KEY_RESIZE and not controller.key(keys.get(key, key), can_confirm=can_confirm):
            return


def launch(find_root, project, demo=False):
    controller = Controller(lambda: LocalData(find_root(), project), demo)
    controller.update(Snapshot() if demo else controller.source.read())
    if sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get('TERM') not in (None, '', 'dumb'):
        try:
            import curses
            from floor_view import render
        except ImportError:
            pass
        else:
            try:
                curses.wrapper(terminal, controller, curses, render)
                return
            except curses.error:
                pass
    plain(controller)
