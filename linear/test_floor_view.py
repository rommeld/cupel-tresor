import unittest

from floor_view import render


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
        for w, h in ((80, 24), (103, 36), (213, 54), (48, 16), (36, 12), (11, 4), (1, 1), (0, 3), (10, 0)):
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
        for w, h in ((80, 24), (103, 36), (140, 45), (213, 54)):
            with self.subTest(w=w, h=h):
                lines = plain(render(w, h, [task(1)], 0, False, 0, crew=CREW))
                deck = next(i for i, line in enumerate(lines) if 'REX CREW / LIVE' in line)
                dispatch = next(i for i, line in enumerate(lines) if 'DISPATCH' in line)
                art = lines[deck + 1:dispatch]
                positions = []
                for name, state in zip(('Ada', 'Lin', 'Ivy', 'Max', 'Kit', 'Jo'),
                                       ('WORK', 'WAITING', 'IDLE', 'OFFLINE', 'WORK', 'UNKNOWN')):
                    y = next(i for i, line in enumerate(art) if f' {name} ' in line)
                    x = art[y].index(name)
                    self.assertIn(state, art[y + 1][x - 3:x + 8])
                    positions.append((y, x))
                self.assertGreater(positions[3][0], positions[0][0])
                self.assertLess(positions[3][1], positions[0][1])
                self.assertTrue(any('=+::::/' in line or '=+::::::/' in line for line in art))
                self.assertGreaterEqual(sum('/.:' in line for line in art), 2)
                self.assertIn('[ LOCAL | IDLE ]', '\n'.join(lines))
                self.assertIn('LOCAL-1', '\n'.join(lines))
                self.assertEqual(any('#####' in line for line in lines), w >= 103)

    def test_demo_station_plaques_survive_foreground_overlap(self):
        expected = dict(Ada='WORK', Lin='IDLE', Ivy='WORK', Max='WAITING', Kit='WORK', Jo='OFFLINE')
        for w, h in ((79, 24), (103, 36), (140, 45), (213, 54)):
            for tick in (0, 2, 7):
                lines = plain(render(w, h, [task(1)], 0, False, tick, demo=True, running=True))
                for name, state in expected.items():
                    with self.subTest(w=w, h=h, tick=tick, name=name):
                        y, line = next((y, line) for y, line in enumerate(lines) if f' {name} ' in line)
                        index = line.index(f' {name} ')
                        left, right = line.rfind('|', 0, index + 1), line.find('|', index + len(name) + 2)
                        self.assertGreaterEqual(left, 0)
                        self.assertGreater(right, index)
                        self.assertRegex(lines[y + 1][left:right + 1], rf'^\| +{state} +\|$')

    def test_crew_animation_and_sources_do_not_invent_live_status(self):
        rows = [task(1, state='In Progress', worker='Worker-1'), task(2, state='In Progress', worker='Stale')]
        base = plain(render(80, 24, rows, 0, False, 0, crew=CREW))
        next_frame = plain(render(80, 24, rows, 0, False, 2, crew=CREW))
        self.assertIn('/<:>/', '\n'.join(base))
        self.assertIn('/<*>/', '\n'.join(next_frame))
        self.assertIn('[x_x]', '\n'.join(base))
        self.assertIn('[x_x]', '\n'.join(next_frame))
        self.assertEqual(render(80, 24, rows, 0, True, 0, crew=CREW),
                         render(80, 24, rows, 0, True, 2, crew=CREW))
        local = '\n'.join(plain(render(80, 24, rows, 0, False, 0, crew=(('fixture-name', 'working'),))))
        self.assertIn('LOCAL CREW / VISIBLE CLAIMS', local)
        self.assertIn('EMPTY', local)
        self.assertNotIn('Ada', local)
        self.assertNotIn('fixture-name', local)
        demo = '\n'.join(plain(render(80, 24, rows, 0, False, 0, demo=True, crew=CREW)))
        self.assertIn('DEMO CREW / SIMULATED', demo)
        self.assertNotIn('REX CREW', demo)
        for scene in (local, demo):
            self.assertIn('=+::::/', scene)
            self.assertIn('[#]', scene)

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
