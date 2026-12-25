"""Pure ASCII compositor for the local shift floor."""

from itertools import groupby
import re
from textwrap import wrap


STATES = {
    'Backlog': ('HOLD', 'dim', 0), 'Todo': ('TODO', 'accent', 1),
    'In Progress': ('WORK', 'accent', 2), 'In Review': ('REVIEW', 'warn', 3),
    'Done': ('DONE', 'good', 4), 'Canceled': ('CANCELED', 'bad', 0),
    'Duplicate': ('DUPLICATE', 'dim', 0),
}
OUTCOMES = {'completed', 'blocked', 'clarification_required', 'failed', 'verification_failed', 'interrupted'}
FILTERS = {*STATES, 'All', 'Active', 'Blocked', 'Review', 'Needs review', 'Open', 'Waiting', 'Working', 'Closed'}
NAMES = ('Ada', 'Lin', 'Ivy', 'Max', 'Kit', 'Jo')
STATUS = {'working': ('WORK', 'ice'), 'waiting': ('WAITING', 'gold'), 'idle': ('IDLE', 'good'),
          'offline': ('OFFLINE', 'muted'), 'unknown': ('UNKNOWN', 'muted')}
BOT = (
    ('pink', '.-o-.', '/===\\', '[^:^]', '<[=]>', ('<:>', '<*>')),
    ('ice', ' .Y. ', '.---.', '|o:o|', '.[#].', ('[>]', '[=]')),
    ('violet', ' \\|/ ', '/~~~\\', '(u.u)', '/[:]\\', ('o-o', '-o-')),
    ('gold', ' _!_ ', '+---+', '[>_<]', '/[+]\\', ('[+]', '[x]')),
    ('good', ' :o: ', '.===.', '{0_0}', '=[_]=', ('{=}', '{#}')),
    ('brand', ' o-o ', '/---\\', '|@.@|', '<[_]>', ('(*)', '(.)')),
)
WORDMARK = (
    '##### ####. ##### .#### .###. ####.',
    '..#.. #...# #.... #.... #...# #...#',
    '..#.. ####. ####. .###. #...# ####.',
    '..#.. #..#. #.... ....# #...# #..#.',
    '..#.. #...# ##### ####. .###. #...#',
)


def safe(value, pattern, fallback=''):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else fallback


def task_id(value):
    return safe(value, r'LOCAL-[0-9]{1,9}', '?')


def worker(row):
    return safe(row.get('worker'), r'Worker-[1-9][0-9]{0,5}|Stale')


def confirmed(row):
    return row.get('state') == 'In Progress' and worker(row).startswith('Worker-')


def signal(row):
    state = row.get('state')
    if state == 'Todo' and row.get('waiting'):
        return 'WAIT', 'warn', 0
    if state == 'In Progress' and not confirmed(row):
        return ('STALE' if worker(row) == 'Stale' else 'CHECK'), 'warn', 0
    return STATES.get(state, ('UNKNOWN', 'dim', 0))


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
        for line in range(y + 1, y + h - 1):
            self.put(line, x, '|' + ' ' * (w - 2) + '|', 'panel')
        self.put(y, x, '[ ' + title.ljust(w - 4) + ' ]', 'heading', w)
        self.put(y + h - 1, x, '+--' + ' ' * (w - 6) + '--+', 'panel')

    def runs(self):
        return [[(''.join(cell[0] for cell in run), style) for style, run in groupby(line, key=lambda cell: cell[1])]
                for line in self.lines]


def roster(crew, rows, demo):
    if demo:
        return 'DEMO CREW / SIMULATED', zip(NAMES, ('working', 'idle', 'working', 'waiting', 'working', 'offline'))
    known = {}
    for name, state in crew:
        if name in NAMES:
            state = state if state in STATUS else 'unknown'
            known[name] = state if known.get(name, state) == state else 'unknown'
    if known:
        return 'REX CREW / LIVE', ((name, known.get(name, 'unknown')) for name in NAMES)
    workers = list(dict.fromkeys(worker(row) for row in rows if confirmed(row)))[:6]
    return 'LOCAL CREW / VISIBLE CLAIMS', [(name, 'working') for name in workers] + [('', '')] * (6 - len(workers))


def sky(screen, y, x, w, tick):
    scale = 2 if w >= 114 else 1
    span = len(WORDMARK[0]) * scale
    middle = x + (w - span) // 2
    for line, pixels in enumerate(WORDMARK):
        for i, pixel in enumerate(pixels):
            if pixel == '#':
                screen.put(y + line, middle + i * scale, '#' * scale, 'ice' if line < 2 else 'brand')
        for i in range(2, w - 2):
            if not middle - 2 <= x + i <= middle + span + 1 and (19 * i + 37 * line) % 71 < 3:
                screen.put(y + line, x + i, '+' if (tick // 6 + i) % 5 == 0 else '.', 'muted')
    screen.put(y + 3, x + 4, ' _||_  _||_', 'violet')
    screen.put(y + 4, x + 4, ' |::|  |::|', 'muted')
    screen.put(y + 4, x + w - 23, r' _/|_/|_/|_ [::]   ', 'violet')
    screen.put(y + 5, x + 1, ('._...__.._' * w)[:w - 2], 'muted')
    screen.put(y + 5, x + w // 2 - 8, '  NIGHT SHIFT  ', 'gold')


def slab(screen, y, left, width, depth):
    shift = 2 * depth
    screen.put(y - depth, left + shift, '.' + '_' * (width - 2) + '.', 'ice')
    for level in range(1, depth):
        edge = left + shift - 2 * level
        screen.put(y - depth + level, edge, '/ ' + '.' * (width - 4) + ' /' + ':|' * level, 'muted')
    screen.put(y, left, '+' + '=' * (width - 2) + '+', 'ice')
    for line in range(3):
        face = ':' * (shift - line) + '/'
        screen.put(y + line, left + width, face, 'violet')


def conveyor(screen, y, x, w, rise, mode, tick):
    rail = {'RUNNING': '>:', 'IDLE': '.:', 'PAUSED': '=:'}[mode]
    style = 'ice' if mode == 'RUNNING' else 'violet'
    ends = [i * w // (rise + 1) for i in range(rise + 2)]
    for step, (left, right) in enumerate(zip(ends, ends[1:])):
        line = y - step
        span = right - left - 1
        screen.put(line, x + left, '/' + (rail * w)[:span], style)
        screen.put(line + 1, x + left, ' \\' + '_' * (span - 1), 'violet')
    for i in range(3):
        at = (w * i // 3 + 4 + (tick if mode == 'RUNNING' else 0)) % w
        step = next(j for j, right in enumerate(ends[1:]) if at < right)
        at = min(ends[step + 1] - 4, max(ends[step] + 1, at))
        screen.put(y - step, x + at, '[#]', 'gold' if mode == 'RUNNING' else 'muted')
    if rise == 2:
        offset = tick % 3 if mode == 'RUNNING' else 0
        screen.put(y - rise, x + w - 5 - offset, '[#]', 'gold' if mode == 'RUNNING' else 'muted')


def crew_deck(screen, y, x, w, h, label, people, mode, tick):
    screen.put(y, x, ' ' + label.ljust(w - 2) + ' ', 'brand', w)
    if w >= 56:
        screen.put(y, x + w - 19, ' BAY 01 // DOCKS ', 'key')
    compact = 4 <= h <= 16
    projected = h >= 4
    if projected:
        conveyor(screen, y + h - 2, x + 1, w - 2, 2 if compact else 4, mode, tick)
    if h >= 23:
        crossover = y + (h + 5) // 2
        conveyor(screen, crossover, x + w // 12, 5 * w // 6, 3, mode, tick + w // 3)
    plaques = []
    for i, (name, state) in enumerate(people):
        status, lamp = STATUS[state] if state else ('EMPTY', 'muted')
        hue, antenna, head, eyes, body, props = BOT[i]
        phase = (tick // 2 + i) % 4
        if state == 'waiting':
            eyes = eyes[0] + ('? ?' if phase == 1 else '?.?') + eyes[-1]
        elif state in ('offline', 'unknown'):
            eyes, hue = eyes[0] + ('x_x' if state == 'offline' else '-?-') + eyes[-1], 'muted'
        elif state == 'idle' and phase == 3:
            eyes = eyes[0] + '-_-' + eyes[-1]
        name = name or f'Dock {i + 1}'
        if projected:
            front, bay = divmod(i, 3)
            width, depth = (max(11, w // 8 + 1), 2) if compact else (w // 7 + 1, 3)
            if len(name) > width - 2:
                name = f'Job {i + 1}'
            center = x + (2 * bay + 1) * w // 6 + (w // 12 if not front else -(w // 12 + 4))
            if compact:
                level = 4 - (bay > 0) if not front else min(h - 3, 8 + (h - 11) // 2) - (bay == 1)
            else:
                level = h - 5 - (bay == 1) if front else 7 - bay
            floor = y + level
            left = max(x + 1, min(x + w - width - 2 * depth - 2, center - width // 2))
            center = left + width // 2
            slab(screen, floor, left, width, depth)
            plaques.extend(((floor + 1, left, width, name, hue if state else 'muted'),
                            (floor + 2, left, width, status, lamp)))
            art = (head, eyes) if compact else (antenna, head, eyes, body)
            if not state:
                art = ('.___.', '|   |')
            for line, part in enumerate(art, floor - len(art)):
                screen.put(line, center - len(part) // 2 - 1, part, hue if state else 'muted')
            prop = props[phase % 2] if state == 'working' else props[0] if state else '[ ]'
            if not compact:
                screen.put(floor - 2, center + 4, '/[]\\', 'violet')
            screen.put(floor - 1, center + 3, '/' + prop + '/', lamp)
            continue
        else:
            left, right = x + i * w // 6, x + (i + 1) * w // 6
            width, text_y = right - left, y + 1
        if len(name) > width:
            name = f'Job {i + 1}'
        screen.put(text_y, left + (width - len(name)) // 2, name, hue if state else 'muted')
        screen.put(text_y + 1, left + (width - len(status)) // 2, status, lamp)
    for line, left, width, text, style in plaques:
        screen.put(line, left, '|' + ' ' * (width - 2) + '|', 'panel')
        screen.put(line, left + (width - len(text)) // 2, text, style)


def tasks(screen, y, x, w, h, rows, selected):
    size = h - 3
    first = max(0, min(len(rows) - size, selected - size // 2))
    excerpt = rows[first:first + size]
    span = f'{first + 1}-{first + len(excerpt)}/{len(rows)}' if excerpt else '0/0'
    screen.box(y, x, w, h, 'DISPATCH  ' + span)
    state_col, crew_col = (15, 25) if w < 42 else (17, 29)
    for column, heading in ((2, 'TASK'), (state_col, 'STATE'), (crew_col, 'CLAIM')):
        screen.put(y + 1, x + column, heading, 'dim', w - column - 2)
    if not excerpt:
        screen.put(y + 2, x + 2, 'No tasks in view.', 'dim', w - 4)
    for i, row in enumerate(excerpt, first):
        line = y + 2 + i - first
        chosen = i == selected
        label, style, _ = signal(row)
        if chosen:
            screen.put(line, x + 1, ' ' * (w - 2), 'selected')
        screen.put(line, x + 2, f'{">" if chosen else " "} {task_id(row.get("id"))}',
                   'selected' if chosen else 'normal', state_col - 3)
        screen.put(line, x + state_col, label, 'selected' if chosen else style, crew_col - state_col - 1)
        screen.put(line, x + crew_col, worker(row) or '-',
                   'selected' if chosen else 'dim', w - crew_col - 2)


def inspect(screen, y, x, w, h, row, detail):
    screen.box(y, x, w, h, 'TASK BLUEPRINT' if detail else 'INSPECTOR')
    if not row:
        screen.put(y + 1, x + 2, 'No task selected.', 'dim', w - 4)
        return
    state = row.get('state')
    label, style, stage = signal(row)
    paths = row.get('paths')
    paths = paths if type(paths) is int and 0 <= paths < 1000000 else 0
    names = ('TODO', 'WORK', 'REVIEW', 'DONE')
    track = ' > '.join(f'[{name}]' if i == stage else name for i, name in enumerate(names, 1))
    waiting = {task_id(dep) for dep in row.get('waiting', ())}
    deps = dict.fromkeys(task_id(dep) for dep in [*row.get('deps', ()), *row.get('waiting', ())])
    outcome = row.get('outcome', '').lower() if isinstance(row.get('outcome'), str) else ''
    outcome = outcome.replace('_', ' ') if outcome in OUTCOMES else '-'
    status = state if state in STATES else 'Unknown'
    if label in ('WAIT', 'STALE', 'CHECK'):
        status += f' / {label}'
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
        (f'Claim: {worker(row) or "none"}   Paths: {paths}', 'normal'),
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
    if not detail and w >= 38 and h >= 8 and all(len(text) <= w - 12 for text, _ in lines[2:5]):
        face = '^_^' if state == 'Done' else 'o_o' if confirmed(row) else '-_-'
        for i, part in enumerate(('/---\\', f'|{face}|', 'o---o'), 3):
            screen.put(y + i, x + w - 8, part, 'good' if state == 'Done' else 'accent')


def keycaps(screen, y, x, w):
    primary = (('Arrows/j/k', 'move'), ('Enter', 'details'), ('Tab', 'filter'))
    secondary = (('p', 'pause/resume (confirm)'), ('d', 'local/demo'), ('Space', 'freeze'), ('?', 'help'), ('q', 'quit'))
    if w < 78:
        secondary = (('p', 'confirm'), ('d', 'demo'), ('Space', 'freeze'), ('?', 'help'), ('q', 'quit'))
    if w < 54:
        primary = (('j/k', 'move'), ('Enter', 'details'), ('Tab', 'filter'))
        secondary = (('p', 'confirm'), ('d', 'demo'), ('Space', 'freeze'), ('?', ''), ('q', ''))
    if w < 41:
        secondary = (('p', 'pause'), ('d', 'demo'), ('Space', 'freeze'), ('?', ''), ('q', ''))
    for line, items in enumerate((primary, secondary), y):
        at = 0
        for key, label in items:
            cap = f'[{key}]'
            screen.put(line, x + at, cap, 'key', w - at)
            at += len(cap)
            if label:
                screen.put(line, x + at, ' ' + label, 'muted', w - at)
                at += len(label) + 1
            at += 1


def render(width, height, rows, selected, paused, tick, *, demo=False, detail=False, filter_name='All', message='',
           running=None, crew=()):
    """Crew telemetry is separate from local queue activity; counters describe visible rows."""
    screen = Screen(width, height)
    w, h = min(width, 140), min(height, 54)
    x, y = (width - w) // 2, (height - h) // 2
    active = sum(map(confirmed, rows))
    mode = 'PAUSED' if paused else 'RUNNING' if (active if running is None else running) else 'IDLE'
    source = 'DEMO' if demo else 'LOCAL'
    clean = ''.join(c if ' ' <= c <= '~' else ' ' for c in message[:w]).strip()
    badge = f'[ {source} | {mode} ]'
    selected = max(0, min(selected, len(rows) - 1))
    row = rows[selected] if rows else None
    if w < 36 or h < 12:
        if w < len(badge):
            short = f'{source} {mode}'
            badge = short if len(short) <= w else source
        screen.put(y, x, '! ' + clean if clean else badge, 'warn' if clean or paused else 'heading', w)
        if h > 1:
            screen.put(y + 1, x, badge if clean else 'SHIFT FLOOR', 'heading', w)
        if h > 2:
            line = f'{task_id(row.get("id"))}: {signal(row)[0]}' if row else 'No tasks in view.'
            screen.put(y + 2, x, line, 'highlight', w)
        if h > 3:
            screen.put(y + h - 1, x, 'j/k move  ? help  q quit', 'dim', w)
        return screen.runs()

    header = 2 + bool(clean)
    full = w >= 72 and h >= 23 and not (detail and h < 30)
    skyline = 6 if full and w >= 86 and h >= 33 else 0
    deck = (h - header - skyline - 3 - (9 if detail and h >= 24 else 8) if full else
            3 if w >= 48 and h >= 16 else 0)
    if full and deck < 11:
        deck = 11
    art = deck + skyline
    available = h - header - art - 3
    wanted = (min(13, 9 + len(row.get('deps', ())) // max(1, (w - 4) // 22)) if detail and row else
              max(len(rows) + 3, 8 if w >= 72 and row and not detail else 4))
    area = min(available, wanted)
    y = (height - (header + art + area + 3)) // 2
    title = ' CUPEL TRESOR / SHIFT FLOOR ' if w >= 48 else ' SHIFT FLOOR '
    screen.put(y, x, title.ljust(w), 'brand', w)
    screen.put(y, x + w - len(badge), badge, 'gold' if paused or demo else 'ice')
    if clean:
        screen.put(y + 1, x, ('! ' + clean).ljust(w), 'highlight', w)
    if filter_name == 'Ready':
        filter_name = 'Todo'
    active_filter = filter_name if filter_name in FILTERS else 'Custom'
    done = sum(row.get('state') == 'Done' for row in rows)
    review = sum(row.get('state') == 'In Review' for row in rows)
    counts = f'view: {active_filter}  /  {len(rows)} visible  /  {active} active  /  {review} review'
    filled = 8 * done // len(rows) if rows else 0
    meter = '[' + '#' * filled + '.' * (8 - filled) + f'] {done}/{len(rows)} done'
    counter = y + header - 1
    screen.put(counter, x, counts, 'dim', w - len(meter) - 2 if w >= 72 else w)
    if w >= 72:
        screen.put(counter, x + w - len(meter), meter, 'good' if done else 'muted')

    motion = 0 if paused else tick
    if skyline:
        sky(screen, y + header, x, w, motion)
    if deck:
        label, people = roster(crew, rows, demo)
        crew_deck(screen, y + header + skyline, x, w, deck, label, people, mode, motion)
    top = y + header + art
    if detail:
        inspect(screen, top, x, w, area, row, True)
    elif w >= 72:
        side = max(34, w * 4 // 10)
        tasks(screen, top, x, w - side - 1, area, rows, selected)
        inspect(screen, top, x + w - side, side, area, row, False)
    else:
        tasks(screen, top, x, w, area, rows, selected)
    footer = top + area
    keycaps(screen, footer + 1, x, w)
    return screen.runs()
