from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from factory_claims import Claims
from factory_final import Finals, fingerprint
from floor import DEMO_CREW, FILTERS, Controller, CrewPoll, LocalData, Snapshot, terminal, theme
from linear_agent import Store
from local import PROJECT, main
from local_board import LocalBoard


class FloorTest(unittest.TestCase):
    def test_sanitized_read_and_confirmed_pause(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = Store(root / 'local.sqlite3')
        board = LocalBoard(store, PROJECT)
        first = board.add('Private title', ['private/path'])
        board.add('Private dependency title', ['another/path'], [first])
        board.comment(first, 'Private history', 'fixture')
        source = LocalData(root, PROJECT)
        controller = Controller(lambda: source)
        existing = set(root.iterdir())
        controller.update(source.read())
        self.assertEqual(controller.rows, [
            dict(id='LOCAL-1', state='Todo', worker='', deps=[], waiting=[], paths=1, outcome='', tree=False),
            dict(id='LOCAL-2', state='Todo', worker='', deps=['LOCAL-1'], waiting=['LOCAL-1'], paths=1,
                 outcome='', tree=False),
        ])
        self.assertEqual(set(root.iterdir()), existing)

        controller.snapshot.message = 'Previous status.'
        controller.key('p', can_confirm=True)
        self.assertEqual(controller.display_message, 'Pause watch? y confirms.')
        self.assertFalse(source.flag.exists())
        controller.key('y', can_confirm=True)
        self.assertTrue(source.flag.is_file())
        self.assertEqual(controller.message, 'Watch paused.')
        controller.key('p', can_confirm=True)
        source.flag.unlink()
        source.flag.touch()
        controller.key('y', can_confirm=True)
        self.assertTrue(source.flag.is_file())
        self.assertEqual(controller.message, 'Pause state changed. Try again.')
        controller.key('p', can_confirm=True)
        controller.key('y', can_confirm=True)
        self.assertFalse(source.flag.exists())

    def test_reads_committed_wal_without_waiting_for_writer_or_revealing_labels(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = Store(root / 'local.sqlite3')
        board = LocalBoard(store, PROJECT)
        first = board.add('First', ['src'])
        second = board.add('Second', ['tests'])
        claims = Claims(store, PROJECT)
        with store.db() as writer:
            claims.acquire(first, 'worker-2', 30)
            claims.acquire(second, 'arbitrary label', 30)
            writer.execute('BEGIN IMMEDIATE')
            writer.execute('UPDATE local_issue SET state=? WHERE issue=?', ('In Progress', first))
            snapshot = LocalData(root, PROJECT).read()
            self.assertEqual([(row['state'], row['worker']) for row in snapshot.rows],
                             [('Todo', 'Worker-2'), ('Todo', '')])

    def test_selection_tracks_task_on_refresh_and_escape_exits_detail(self):
        controller = Controller(None)
        row = dict(id='LOCAL-2', state='Todo', waiting=[])
        before = row | {'id': 'LOCAL-1'}
        controller.update(Snapshot([row]))
        controller.key('enter')
        controller.update(Snapshot([before, row]))
        self.assertEqual(controller.selected, 1)
        self.assertTrue(controller.detail)
        controller.key('enter')
        self.assertFalse(controller.detail)
        controller.key('enter')
        controller.key('\x1b')
        controller.key('up')
        controller.key('\t')
        self.assertFalse(controller.detail)
        self.assertEqual(controller.selected, 0)
        self.assertEqual(controller.rows, [before, row])

    def test_todo_includes_all_todo_and_waiting_keeps_visible_gates(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = Store(root / 'local.sqlite3')
        board = LocalBoard(store, PROJECT)
        claims = Claims(store, PROJECT)
        blocked = []
        for kind in ('claim', 'pending', 'conflict'):
            prior = board.add('Prerequisite', ['prior'])
            direct = board.add('Direct', ['direct'])
            blocked.append(board.add('Dependent', ['dependent'], [prior]))
            board.transition(prior, 'Todo', 'Done')
            for issue in (prior, direct):
                run = claims.acquire(issue, 'worker-1', 30)
                if kind != 'claim':
                    Finals(board, claims, [issue])
                    store.save('''INSERT INTO factory_final(project, issue, run, target, fingerprint, status)
                                  VALUES (?,?,?,?,?,?)''', PROJECT, issue, run, 'In Review',
                               fingerprint(board.read()[issue]), kind)
                    claims.release(issue, run)
        prior = board.add('Unfinished prerequisite', ['other'])
        dependent = board.add('Dependent', ['dependent'], [prior])
        cards = board.read()
        controller = Controller(lambda: LocalData(root, PROJECT))
        controller.update(controller.source.read())
        rows = {row['id']: row for row in controller.rows}
        for issue in [*blocked, dependent]:
            card = cards[issue]
            self.assertEqual(rows[card['identifier']]['waiting'], [cards[card['blockers'][0]]['identifier']])
        controller.key('\t')
        self.assertEqual(FILTERS[controller.filter], 'Todo')
        self.assertEqual([row['id'] for row in controller.rows],
                         [card['identifier'] for card in cards.values()
                          if card['state'] == 'Todo' and card['id'] != board.goal])
        controller.key('\t')
        controller.key('\t')
        self.assertEqual(FILTERS[controller.filter], 'Waiting')
        self.assertEqual({row['id'] for row in controller.rows},
                         {card['identifier'] for card in cards.values()} - {'LOCAL-0', cards[prior]['identifier']})

    def test_running_requires_confirmed_worker_in_progress(self):
        controller = Controller(None)
        row = dict(id='LOCAL-1', state='In Progress', worker='Stale', waiting=[])
        token = (('fixture',), None)
        controller.update(Snapshot([row], token))
        self.assertFalse(controller.running)
        controller.update(Snapshot([row | {'worker': ''}], token))
        self.assertFalse(controller.running)
        controller.update(Snapshot([row | {'worker': 'Worker-1'}], token))
        controller.key('\t')
        self.assertTrue(controller.running)
        self.assertEqual(controller.rows, [])

    def test_demo_cannot_mutate_and_runs_without_a_checkout(self):
        source = Mock()
        source.read.return_value = Snapshot(token=(('fixture',), None))
        make_source = Mock(return_value=source)
        controller = Controller(make_source, demo=True)
        controller.update(Snapshot())
        original = controller.rows
        self.assertGreaterEqual(len(original), 6)
        self.assertEqual({row['worker'] for row in original if row['worker']}, {'Worker-1', 'Worker-2'})
        for key in ('p', 'y', ' '):
            controller.key(key)
        controller.frame()
        self.assertEqual(controller.tick, 0)
        make_source.assert_not_called()
        controller.key(' ')
        for _ in range(12):
            controller.frame()
        self.assertNotEqual(controller.rows, original)
        self.assertEqual([row['id'] for row in controller.rows], [row['id'] for row in original])
        controller.key('\t')
        self.assertFalse(any(row['worker'] for row in controller.rows))
        self.assertTrue(controller.running)
        controller.key('d')
        self.assertFalse(controller.demo)
        source.read.assert_called_once()
        controller.key('d')
        self.assertTrue(controller.demo)
        self.assertFalse(controller.snapshot.paused)
        controller.key('p')
        controller.key('y')
        source.toggle.assert_not_called()
        self.assertFalse(controller.key('q'))

        with patch('local.checkout', side_effect=AssertionError), redirect_stdout(StringIO()) as out:
            self.assertEqual(main(['tui', '--demo']), 0)
        self.assertEqual(out.getvalue().splitlines()[0], 'DEMO | Simulated shift')

    def test_terminal_reserves_last_column_and_passes_unfiltered_activity(self):
        controller = Controller(None, demo=True)
        controller.update(Snapshot())
        controller.key('\t')
        screen = Mock()
        screen.getmaxyx.return_value = (10, 40)
        screen.getyx.return_value = (0, 39)
        screen.get_wch.return_value = 'q'
        curses = Mock()
        render = Mock(return_value=[[(39 * 'x', 'dim')]])
        with patch.dict('os.environ', {'NO_COLOR': ''}):
            terminal(screen, controller, curses, render)
        curses.has_colors.assert_not_called()
        self.assertEqual(render.call_args.args[:2], (39, 10))
        self.assertTrue(render.call_args.kwargs['running'])
        self.assertTrue(render.call_args.kwargs['demo'])
        self.assertEqual(render.call_args.kwargs['crew'], DEMO_CREW)
        screen.addnstr.assert_called_once_with(0, 0, 39 * 'x', 39, 0)

    def test_crew_sampling_is_opt_in_single_flight_and_discards_demo_overlap(self):
        started, release = Event(), Event()

        def delayed():
            started.set()
            if not release.wait(5):
                raise TimeoutError
            return (('Kit', 'working'),)

        fixtures = iter((delayed, lambda: (('ada', 'idle'), ('private label', 'working')), lambda: ()))
        read = Mock(side_effect=lambda: next(fixtures)())
        poll = CrewPoll()
        with patch.dict('sys.modules', {'floor_crew': SimpleNamespace(read_crew=read)}):
            self.assertEqual(poll.poll(0, demo=True), DEMO_CREW)
            read.assert_not_called()
            self.assertEqual(poll.poll(0, demo=False), ())
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(poll.poll(2, demo=False), ())
                self.assertEqual(poll.poll(4, demo=True), DEMO_CREW)
                read.assert_called_once()
            finally:
                release.set()
                poll.thread.join(5)
            self.assertEqual(poll.poll(6, demo=False), ())
            poll.thread.join(5)
            self.assertEqual(poll.poll(7, demo=False), (('Ada', 'idle'),))
            poll.poll(8, demo=False)
            poll.thread.join(5)
            self.assertEqual(poll.poll(9, demo=False), ())
            self.assertEqual(poll.status, 'Rex crew unavailable.')

    def test_night_palette_uses_raised_panel_and_contrasting_selection(self):
        curses = Mock(COLORS=256, A_BOLD=1, A_REVERSE=2, error=RuntimeError)
        curses.color_pair.side_effect = lambda index: 256 * index
        screen = Mock()
        with patch.dict('os.environ', clear=True):
            styles = theme(screen, curses)
        self.assertNotEqual(styles['normal'], styles['panel'])
        self.assertNotEqual(styles['pink'], styles['violet'])
        self.assertEqual(styles['selected'] & curses.A_REVERSE, 0)
        self.assertIn((styles['selected'] // 256, 17, 51), [call.args for call in curses.init_pair.call_args_list])
        screen.bkgd.assert_called_once_with(' ', styles['normal'])

    def test_terminal_refuses_clipped_pause_and_cancels_on_resize(self):
        for width, resize, confirmed in (
            (20, False, False), (40, True, False), (40, False, True),
        ):
            with self.subTest(width=width, resize=resize):
                source = Mock()
                source.read.return_value = Snapshot(token=(('fixture',), None))
                controller = Controller(lambda: source)
                controller.update(source.read())
                screen = Mock()
                keys = iter(['p', 410, 'y', 'q'] if resize else ['p', 'y', 'q'])
                current = (8, width)

                def get_key():
                    nonlocal current
                    key = next(keys)
                    if key == 410:
                        current = (4, 20)
                    return key

                screen.getmaxyx.side_effect = lambda: current
                screen.get_wch.side_effect = get_key
                screen.getyx.return_value = (0, 0)
                curses = Mock(KEY_RESIZE=410, error=RuntimeError)
                curses.has_colors.return_value = False
                terminal(screen, controller, curses, Mock(return_value=[]))
                if confirmed:
                    screen.addnstr.assert_called_once_with(0, 0, 'Pause watch? y confirms.'.ljust(39),
                                                           39, curses.A_REVERSE)
                    source.toggle.assert_called_once()
                else:
                    source.toggle.assert_not_called()
