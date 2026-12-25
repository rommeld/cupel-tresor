"""Pure ASCII compositor for the local shift floor."""

from itertools import groupby
import re
from textwrap import wrap


STATES = {
    'Backlog': ('HOLD', 'dim', 0), 'Todo': ('READY', 'accent', 1),
    'In Progress': ('WORK', 'accent', 2), 'In Review': ('REVIEW', 'warn', 3),
    'Done': ('DONE', 'good', 4), 'Canceled': ('CANCELED', 'bad', 0),
    'Duplicate': ('DUPLICATE', 'dim', 0),
}
OUTCOMES = {'completed', 'blocked', 'clarification_required', 'failed', 'verification_failed', 'interrupted'}
FILTERS = {*STATES, 'All', 'Active', 'Ready', 'Blocked', 'Review', 'Needs review', 'Open', 'Waiting', 'Working', 'Closed'}


def safe(value, pattern, fallback=''):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else fallback


def task_id(value):
    return safe(value, r'LOCAL-[0-9]{1,9}', '?')


def worker(row):
    return safe(row.get('worker'), r'Worker-[1-9][0-9]{0,5}|Stale')


class Screen:
    def __init__(self, width, height):
        self.width = width
        self.lines = [[(' ', 'normal')] * width for _ in range(height)]

    def put(self, y, x, text, style='normal', limit=None):
        if not 0 <= y < len(self.lines):
            return
        start, end = max(0, -x), min(len(text), self.width - x)
        if limit is not None:
            end = min(end, limit)
        if start < end:
            self.lines[y][x + start:x + end] = [(c, style) for c in text[start:end]]

    def box(self, y, x, w, h, title):
        self.put(y, x, '+' + '-' * (w - 2) + '+', 'dim')
        self.put(y + h - 1, x, '+' + '-' * (w - 2) + '+', 'dim')
        for line in range(y + 1, y + h - 1):
            self.put(line, x, '|', 'dim')
            self.put(line, x + w - 1, '|', 'dim')
        self.put(y, x + 2, ' ' + title + ' ', 'heading', w - 4)

    def runs(self):
        return [[(''.join(cell[0] for cell in run), style) for style, run in groupby(line, key=lambda cell: cell[1])]
                for line in self.lines]


def scenery(screen, y, x, w, h, mode, tick):
    bottom = y + h - 1
    motion = tick if mode != 'PAUSED' else 0
    for row in range(h - 2):
        for col in range(1, w - 1):
            if (col * 17 + row * 31) % 61 < 2:
                screen.put(y + row, x + col, '.', 'dim')
    if h >= 10:
        horizon = '._..._...|..._.'
        screen.put(bottom - 6, x + 1, (horizon * w)[:w - 2], 'dim')
        screen.put(y + 1, x + w // 2 - 11, '< .  NIGHT SHIFT  . >', 'dim')
        screen.put(y + 3, x + w // 2 - 7, '::  BAY  01  ::', 'accent')

    left, right = x + 3, x + w - 20
    for col in (left + 3, left + 10):
        screen.put(bottom - 6, col, '_||_', 'accent')
        screen.put(bottom - 5, col, '|==|', 'dim')
        screen.put(bottom - 4, col, '|  |', 'dim')
        puff = ('  .', ' .o', ' oO', '  ~')[(motion // 2 + col) % 4]
        if h >= 8:
            screen.put(bottom - 7, col + 1, puff if mode != 'PAUSED' else '  .', 'dim')
        elif mode != 'PAUSED':
            screen.put(bottom - 6, col + 4, puff, 'dim')
        if h >= 10 and mode != 'PAUSED':
            screen.put(bottom - 8, col + 2 + motion // 4 % 3, ' . o', 'dim')

    screen.put(bottom - 3, left, '.--------------.', 'accent')
    screen.put(bottom - 2, left, '|:: BOILER     |', 'dim')
    lamp = 'warn' if mode == 'PAUSED' else 'good' if mode == 'RUNNING' else 'accent'
    screen.put(bottom - 2, left + 12, '*' if motion % 8 < 6 else 'o', lamp)
    screen.put(bottom - 5, right, '+----[ GANTRY ]-+', 'accent')
    screen.put(bottom - 4, right, r'|    \     /    |', 'dim')
    hook = right + 6 + (motion // 2 % 6 if mode == 'RUNNING' else 3)
    screen.put(bottom - 4, hook, '|', 'warn')
    screen.put(bottom - 3, hook - 1, '<J>', 'warn')
    screen.put(bottom - 2, right, '| [__]     [__] |', 'dim')

    start = left + 17
    for col in range(start, right - 13, 9):
        screen.put(bottom - 5, col, '  /|     ', 'accent')
        screen.put(bottom - 4, col, '_/ |_____', 'accent')
        screen.put(bottom - 3, col, '|[=][=] :', lamp)
        screen.put(bottom - 2, col, '|_______:', 'dim')
        if mode == 'RUNNING' and (col // 9 + motion // 3) % 4 == 0:
            screen.put(bottom - 3, col + 2, '*', 'warn')

    rail = '=:=:' if mode == 'PAUSED' else '=>=>' if mode == 'RUNNING' else '=-=-'
    phase = motion % len(rail) if mode == 'RUNNING' else 0
    screen.put(bottom - 1, x + 1, ('[' + (rail * w)[phase:phase + w - 4] + ']'), 'accent')
    if mode == 'RUNNING':
        col = x + 2 + motion % (w - 8)
        screen.put(bottom - 1, col, '[::]', 'warn')
    face = {'RUNNING': 'o_o', 'PAUSED': '-_-', 'IDLE': '._.'}[mode]
    screen.put(bottom - 3, right - 8, '/---\\', 'good')
    screen.put(bottom - 2, right - 8, f'|{face}|', lamp)
    screen.put(bottom, x + 1, ('-' * (w - 2)), 'dim')
    screen.put(bottom, x + 3, f'[ {mode} ]', lamp)
    screen.put(bottom, x + w - 18, '[ POWER / BELT ]', 'dim')


def tasks(screen, y, x, w, h, rows, selected):
    size = h - 3
    first = max(0, min(len(rows) - size, selected - size // 2))
    excerpt = rows[first:first + size]
    span = f'{first + 1}-{first + len(excerpt)}/{len(rows)}' if excerpt else '0/0'
    screen.box(y, x, w, h, 'DISPATCH  ' + span)
    state_col, crew_col = (15, 25) if w < 42 else (17, 29)
    for column, heading in ((2, 'TASK'), (state_col, 'STATE'), (crew_col, 'CREW')):
        screen.put(y + 1, x + column, heading, 'dim', w - column - 2)
    if not excerpt:
        screen.put(y + 2, x + 2, 'No tasks in view.', 'dim', w - 4)
    for i, row in enumerate(excerpt, first):
        line = y + 2 + i - first
        chosen = i == selected
        label, style, _ = STATES.get(row.get('state'), ('UNKNOWN', 'dim', 0))
        if chosen:
            screen.put(line, x + 1, ' ' * (w - 2), 'highlight')
        screen.put(line, x + 2, f'{">" if chosen else " "} {task_id(row.get("id"))}',
                   'highlight' if chosen else 'normal', state_col - 3)
        screen.put(line, x + state_col, label, 'highlight' if chosen else style, crew_col - state_col - 1)
        screen.put(line, x + crew_col, worker(row) or ('WAIT' if row.get('waiting') else '-'),
                   'highlight' if chosen else 'dim', w - crew_col - 2)


def inspect(screen, y, x, w, h, row, detail):
    screen.box(y, x, w, h, 'TASK BLUEPRINT' if detail else 'INSPECTOR')
    if not row:
        screen.put(y + 1, x + 2, 'No task selected.', 'dim', w - 4)
        return
    state = row.get('state')
    _, style, stage = STATES.get(state, ('UNKNOWN', 'dim', 0))
    paths = row.get('paths')
    paths = paths if type(paths) is int and 0 <= paths < 1000000 else 0
    names = ('READY', 'WORK', 'REVIEW', 'DONE')
    track = ' > '.join(f'[{name}]' if i == stage else name for i, name in enumerate(names, 1))
    waiting = {task_id(dep) for dep in row.get('waiting', ())}
    deps = dict.fromkeys(task_id(dep) for dep in [*row.get('deps', ()), *row.get('waiting', ())])
    outcome = row.get('outcome', '').lower() if isinstance(row.get('outcome'), str) else ''
    outcome = outcome.replace('_', ' ') if outcome in OUTCOMES else '-'
    status = state if state in STATES else 'Unknown'
    if worker(row) == 'Stale':
        action = 'Stale claim: inspect before retry.'
    elif waiting:
        action = 'Await prerequisites or inspect.'
    else:
        action = {'In Review': 'Human review required.', 'Done': 'No action needed.',
                  'In Progress': 'Inspect active work.' if worker(row) else 'Crew not confirmed.'
                  }.get(state, 'Enter toggles task details.')
    lines = [
        (f'{task_id(row.get("id"))} / {status}', style),
        (track if w >= 34 else '>'.join(f'[{n[0]}]' if i == stage else n[0] for i, n in enumerate(names, 1)), style),
        (f'Crew: {worker(row) or "none"}   Paths: {paths}', 'normal'),
        (f'Last: {outcome}   Tree: {"yes" if row.get("tree") else "no"}', 'dim'),
        (action, 'warn' if waiting or state == 'In Review' else 'accent'),
    ]
    if detail:
        lines += [('PREREQUISITES', 'heading')]
        text = ', '.join(f'{dep} ({"waiting" if dep in waiting else "met"})' for dep in deps) or 'None'
    else:
        text = f'Deps: {len(deps)} / waiting: {len(waiting)}'
        if waiting:
            text += '  ' + ', '.join(sorted(waiting))
    lines.extend((part, 'warn' if waiting else 'dim') for part in wrap(text, w - 4))
    if len(lines) > h - 2:
        lines = lines[:h - 3] + [(f'... {len(lines) - h + 3} more lines', 'dim')]
    for line, (text, style) in enumerate(lines, y + 1):
        screen.put(line, x + 2, text, style, w - 4)


def render(width, height, rows, selected, paused, tick, *, demo=False, detail=False, filter_name='All', message=''):
    screen = Screen(width, height)
    w, h = min(width, 112), min(height, 46)
    x, y = (width - w) // 2, (height - h) // 2
    mode = ('PAUSED' if paused else 'RUNNING' if any(row.get('state') == 'In Progress'
            and worker(row).startswith('Worker-') for row in rows) else 'IDLE')
    source = 'DEMO' if demo else 'LOCAL'
    clean = ''.join(c if ' ' <= c <= '~' else ' ' for c in message[:w]).strip()
    notice = '! ' + clean if clean else f'{source} / {mode}'
    selected = max(0, min(selected, len(rows) - 1))
    row = rows[selected] if rows else None
    if w < 36 or h < 12:
        screen.put(y, x, notice, 'warn' if clean or paused else 'heading', w)
        if h > 1:
            screen.put(y + 1, x, f'{source} SHIFT FLOOR / {mode}', 'heading', w)
        if h > 2:
            line = f'{task_id(row.get("id"))}: {STATES.get(row.get("state"), ("?",))[0]}' if row else 'No tasks in view.'
            screen.put(y + 2, x, line, 'highlight', w)
        if h > 3:
            screen.put(y + h - 1, x, 'j/k move  ? help  q quit', 'dim', w)
        return screen.runs()

    title = ' CUPEL TRESOR / SHIFT FLOOR '
    badge = f'[ {source} | {mode} ]'
    if w < len(title) + len(badge):
        badge = f'[ {source} ]'
    screen.put(y, x, title, 'heading', w - len(badge))
    screen.put(y, x + w - len(badge), badge, 'warn' if paused or demo else 'accent')
    screen.put(y + 1, x, notice.ljust(w), 'highlight' if clean else 'accent', w)
    active_filter = filter_name if filter_name in FILTERS else 'Custom'
    counts = [f'{len(rows)} visible', f'view: {active_filter}']
    for state, label in (('In Progress', 'work'), ('In Review', 'review'), ('Done', 'done')):
        counts.append(f'{sum(row.get("state") == state for row in rows)} {label}')
    screen.put(y + 2, x, '  /  '.join(counts), 'dim', w)

    art = min(16, 7 + max(0, h - 24) // 2) if w >= 60 and h >= 21 else 0
    if art:
        scenery(screen, y + 3, x, w, art, mode, tick)
    top = y + 3 + art
    area = y + h - 3 - top
    if detail:
        inspect(screen, top, x, w, area, row, True)
    elif w >= 72:
        side = max(34, w * 4 // 10)
        tasks(screen, top, x, w - side - 1, area, rows, selected)
        inspect(screen, top, x + w - side, side, area, row, False)
    else:
        tasks(screen, top, x, w, area, rows, selected)
    screen.put(y + h - 3, x, '-' * w, 'dim')
    first = 'Arrows/j/k move | Enter details | Tab filter' if w >= 48 else 'j/k move  Enter details  Tab filter'
    second = ('p pause/resume (confirm) | d demo | Space freeze | ? help | q quit' if w >= 67 else
              'p confirm | d demo | Space freeze | ? help | q quit' if w >= 51 else
              'p confirm d demo Space freeze ? q')
    screen.put(y + h - 2, x, first, 'accent', w)
    screen.put(y + h - 1, x, second, 'dim', w)
    return screen.runs()
