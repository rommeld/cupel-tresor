import unittest
from unittest.mock import patch

from floor import Controller
from floor_view import NAMES, STATUS, render


STYLES = {'normal', 'dim', 'accent', 'good', 'warn', 'bad', 'highlight', 'heading',
          'pink', 'violet', 'ice', 'gold', 'panel', 'selected', 'key', 'brand', 'muted'}
CREW = (('Ada', 'working'), ('Lin', 'waiting'), ('Ivy', 'idle'), ('Max', 'offline'),
        ('Kit', 'working'), ('Jo', 'unknown'))


def task(n, **fields):
    return dict(id=f'LOCAL-{n}', state='Todo', worker='', deps=[], waiting=[], paths=1, outcome='', tree=False) | fields


def plain(frame):
    return [''.join(text for text, _ in line) for line in frame]


class FloorViewTest(unittest.TestCase):
    def test_exact_printable_bounds_in_all_layouts(self):
        rows = [task(1, state='In Progress', worker='Worker-1'), task(2, state='Canceled')]
        for w, h in ((80, 24), (72, 31), (103, 36), (90, 53), (213, 54), (48, 16), (36, 12), (11, 4),
                     (1, 1), (0, 3), (10, 0)):
            for detail in (False, True):
                with self.subTest(w=w, h=h, detail=detail):
                    frame = render(w, h, rows, 0, False, 7, detail=detail, message='Confirm\nnext\x1b', crew=CREW)
                    self.assertEqual(len(frame), h)
                    for line, text in zip(frame, plain(frame)):
                        self.assertEqual(len(text), w)
                        self.assertTrue(all(32 <= ord(char) <= 126 for char in text))
                        self.assertTrue(all(style in STYLES for _, style in line))
        large = plain(render(213, 54, rows, 0, False, 0))
        self.assertTrue(all(not line[:36].strip() and not line[176:].strip() for line in large))
        compact = plain(render(36, 12, rows, 0, False, 0, demo=True, message='Confirm pause?'))
        self.assertIn('DEMO', compact[0])
        self.assertIn('! Confirm pause?', compact[1])

    def test_animation_respects_claims_and_pause(self):
        doing = [task(1, state='In Progress', worker='Worker-1')]
        frame = render(80, 24, doing, 0, False, 0)
        self.assertIn('[ LOCAL | RUNNING ]', '\n'.join(plain(frame)))
        self.assertNotEqual(frame, render(80, 24, doing, 0, False, 9))
        paused = render(80, 24, doing, 0, True, 0)
        self.assertEqual(paused, render(80, 24, doing, 0, True, 9))
        self.assertIn('[ LOCAL | PAUSED ]', '\n'.join(plain(paused)))
        idle = '\n'.join(plain(render(80, 24, [task(1, state='In Progress', worker='Stale')], 0, False, 9)))
        self.assertIn('[ LOCAL | IDLE ]', idle)
        self.assertIn('Stale claim:', idle)

    def test_six_crew_stations_are_legible_without_color(self):
        for w, h in ((79, 24), (103, 36), (140, 46), (210, 54)):
            with self.subTest(w=w, h=h):
                lines = plain(render(w, h, [task(1)], 0, False, 0, crew=CREW))
                deck = next(i for i, line in enumerate(lines) if 'REX CREW / LIVE' in line)
                dispatch = next(i for i, line in enumerate(lines) if 'DISPATCH' in line)
                art = lines[deck + 1:dispatch]
                for (name, state), following in zip(CREW, (*NAMES[1:], '')):
                    line = next(line for line in art if f'@{name} ' in line)
                    at = line.index(f'@{name} ') + 1
                    end = line.find(f'@{following} ', at) if following else -1
                    self.assertEqual(line[at:end if end >= 0 else None].split()[-1], f'[{STATUS[state][0]}]')
                self.assertEqual(sum(line.count('[#]') for line in art), 6)
                self.assertTrue(any('Ada Ops' in line for line in art))
                self.assertIn('[ LOCAL | IDLE ]', '\n'.join(lines))
                self.assertIn('LOCAL-1', '\n'.join(lines))
                self.assertEqual(any('#####' in line for line in lines), w >= 103)

    def test_sprite_paths_walk_dwell_and_return_without_overlaps(self):
        flags = []
        glyphs = '@%$&~;'

        def silhouette(index, state, tick, *, walking, facing, compact):
            flags.append((state, walking, facing))
            sw, sh = (5, 3) if compact else (7, 5)
            return (((glyphs[index], 'selected'),) * sw,) * sh

        for w, h in ((79, 24), (103, 36), (140, 46), (210, 54)):
            with self.subTest(w=w, h=h), patch('floor_view.sprite', side_effect=silhouette):
                positions = [[] for _ in NAMES]
                crew = tuple(zip(NAMES, ('working', 'idle', 'working', 'waiting', 'offline', 'unknown')))
                for tick in range(72):
                    flags.clear()
                    frame = render(w, h, [task(1)], 0, False, tick, crew=crew)
                    pixels = [(y, x, char) for y, line in enumerate(frame)
                              for x, char in enumerate(''.join(text if style == 'selected' else ' ' * len(text)
                                                               for text, style in line)) if char in glyphs]
                    self.assertEqual(len(flags), 6)
                    for i, ((state, walking, facing), (_, expected)) in enumerate(zip(flags, crew)):
                        self.assertEqual(state, expected)
                        cells = [(x, y) for y, x, glyph in pixels if glyph == glyphs[i]]
                        self.assertEqual(len(cells), 15 if h <= 36 else 35)
                        x, y = cells[0]
                        positions[i].append((x, y, walking, facing))
                for i, path in enumerate(positions):
                    if i >= 3:
                        self.assertEqual(len(set(path)), 1)
                        self.assertFalse(path[0][2])
                        continue
                    stops = {x for x, _, walking, _ in path if not walking}
                    self.assertEqual(len(stops), 2)
                    self.assertGreaterEqual(max(stops) - min(stops), 6)
                    self.assertEqual({facing for _, _, walking, facing in path if walking}, {-1, 1})
                    if h >= 36:
                        self.assertGreater(len({y for _, y, _, _ in path}), 1)
                    self.assertTrue(all(abs(a[0] - b[0]) <= 2 and abs(a[1] - b[1]) <= 1
                                        for a, b in zip(path, path[1:])))

    def test_platform_edges_and_side_faces_survive_animation(self):
        for width, height in ((103, 36), (140, 46), (210, 54)):
            for tick in range(0, 60, 3):
                with self.subTest(width=width, height=height, tick=tick):
                    lines = plain(render(width, height, [], 0, False, tick))
                    self.assertEqual(sum(line.rstrip().endswith('+::/') for line in lines), 2)
                    self.assertEqual(sum(line.rstrip().endswith('|:/') for line in lines), 2)
                    sides = [(y, line.rindex('/:|')) for y, line in enumerate(lines) if line.rstrip().endswith('/:|')]
                    self.assertGreaterEqual(len(sides), 8)
                    self.assertTrue(all(b[0] != a[0] + 1 or b[1] == a[1] - 1 for a, b in zip(sides, sides[1:])))
                    self.assertTrue(all(sum(f'[{bay}]' in line for line in lines) == 1
                                        for bay in ('RELAY', 'FORGE', 'LIFT', 'DIAG', 'MILL', 'SCAN')))
                    self.assertEqual(sum(line.count('[#]') for line in lines), 6)

    def test_space_keeps_the_current_animation_frame(self):
        controller = Controller(None, True)
        controller.frame()
        before = render(79, 24, controller.rows, 0, False, controller.tick, demo=True)
        controller.key(' ')
        controller.frame()
        self.assertEqual(before, render(79, 24, controller.rows, 0, False, controller.tick, demo=True))

    def test_crew_animation_and_sources_do_not_invent_live_status(self):
        rows = [task(1, state='In Progress', worker='Worker-1'), task(2, state='In Progress', worker='Stale')]
        self.assertEqual(render(80, 24, rows, 0, True, 0, crew=CREW),
                         render(80, 24, rows, 0, True, 2, crew=CREW))
        local = '\n'.join(plain(render(80, 24, rows, 0, False, 0, crew=(('fixture-name', 'working'),))))
        self.assertIn('LOCAL CREW / VISIBLE CLAIMS', local)
        self.assertRegex(local, r'Bot 2 +\[IDLE\]')
        self.assertNotIn('Ada', local)
        self.assertNotIn('fixture-name', local)
        idle = render(79, 24, [], 0, False, 0, running=False)
        self.assertNotEqual(idle, render(79, 24, [], 0, False, 9, running=False))
        self.assertNotIn('WORK', '\n'.join(plain(idle)))
        demo = '\n'.join(plain(render(80, 24, rows, 0, False, 0, demo=True, crew=CREW)))
        self.assertIn('DEMO CREW / SIMULATED', demo)
        self.assertNotIn('REX CREW', demo)
        for scene in (local, demo):
            self.assertIn('[#]', scene)

    def test_compact_crew_labels_preserve_worker_numbers(self):
        rows = [task(i, state='In Progress', worker=f'Worker-{i}') for i in (1, 2, 10)]
        lines = plain(render(48, 16, rows, 0, False, 0))
        deck = next(i for i, line in enumerate(lines) if 'LOCAL CREW' in line)
        self.assertEqual(lines[deck + 1].split()[:3], [':W-1', ':W-2', ':W-10'])
        self.assertEqual(lines[deck + 2].split()[:3], ['WORK', 'WORK', 'WORK'])

    def test_activity_override_survives_filter_without_claiming_visible_work(self):
        rows = [task(1, state='In Progress'), task(2, state='In Progress', worker='Stale'),
                task(3, waiting=['LOCAL-1'])]
        idle = '\n'.join(plain(render(103, 36, rows, 0, False, 8)))
        self.assertIn('[ LOCAL | IDLE ]', idle)
        self.assertNotIn('LOCAL / IDLE', idle)
        self.assertRegex(idle, r'LOCAL-3 +WAIT\b')
        self.assertNotRegex(idle, r'LOCAL-3 +READY\b')
        for paused, running, badge in ((False, True, 'RUNNING'), (False, False, 'IDLE'), (True, True, 'PAUSED')):
            with self.subTest(paused=paused, running=running):
                text = '\n'.join(plain(render(103, 36, [], 0, paused, 8, running=running, filter_name='Done')))
                self.assertIn(f'[ LOCAL | {badge} ]', text)
                self.assertIn('No tasks in view.', text)

    def test_todo_labels_do_not_claim_scheduler_readiness(self):
        rows = [task(1), task(2, waiting=['LOCAL-1'])]
        for filter_name in ('Todo', 'Ready'):
            with self.subTest(filter_name=filter_name):
                text = '\n'.join(plain(render(80, 24, rows, 0, False, 0, filter_name=filter_name)))
                self.assertIn('view: Todo', text)
                self.assertRegex(text, r'LOCAL-1 +TODO\b')
                self.assertRegex(text, r'LOCAL-2 +WAIT\b')
                self.assertIn('[TODO] > WORK > REVIEW > DONE', text)
                self.assertNotIn('READY', text)

    def test_completed_board_does_not_stretch_panels(self):
        rows = [task(i, state='Done') for i in range(1, 4)]
        lines = plain(render(140, 45, rows, 0, False, 0))
        top = next(i for i, line in enumerate(lines) if 'DISPATCH' in line)
        bottom = next(i for i in range(top + 1, len(lines)) if lines[i].lstrip().startswith('+'))
        self.assertLessEqual(bottom - top, 8)
        self.assertIn('3/3 done', '\n'.join(lines))

    def test_selected_row_scrolls_and_details_distinguish_prerequisites(self):
        rows = [task(i) for i in range(1, 31)]
        rows[-1] = task(30, deps=['LOCAL-2', 'LOCAL-3'], waiting=['LOCAL-3'], paths=3, tree=True, outcome='blocked')
        frame = render(80, 24, rows, 29, False, 0, filter_name='Blocked')
        self.assertTrue(any('> LOCAL-30' in text and style == 'selected' for line in frame for text, style in line))
        listing = '\n'.join(plain(frame))
        self.assertIn('view: Blocked', listing)
        self.assertNotIn('> LOCAL-1 ', listing)
        details = '\n'.join(plain(render(80, 24, rows, 29, False, 0, detail=True)))
        for value in ('TASK BLUEPRINT', 'LOCAL-30 / Todo / WAIT', 'Paths: 3', 'Last: blocked', 'Tree: yes',
                      'LOCAL-2 (met)', 'LOCAL-3 (waiting)', '[Enter] details', '[p] pause/resume (confirm)', '[Space] freeze'):
            self.assertIn(value, details)

    def test_does_not_render_unrecognized_row_values(self):
        rows = [task(1, id='fixture-id', state='fixture-state', worker='fixture-worker', title='fixture-title',
                     deps=['fixture-dependency'], waiting=[], paths='/fixture-path', outcome='fixture-outcome')]
        text = '\n'.join(plain(render(103, 36, rows, 0, False, 0, detail=True, filter_name='fixture-filter')))
        self.assertNotIn('fixture-', text)


if __name__ == '__main__':
    unittest.main()
