from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from factory_claims import Claims
from floor import Controller, LocalData, Snapshot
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
        controller = Controller(source)
        existing = set(root.iterdir())
        controller.update(source.read())
        self.assertEqual(controller.rows, [
            dict(id='LOCAL-1', state='Todo', worker='', deps=[], waiting=[], paths=1, outcome='', tree=False),
            dict(id='LOCAL-2', state='Todo', worker='', deps=['LOCAL-1'], waiting=['LOCAL-1'], paths=1,
                 outcome='', tree=False),
        ])
        self.assertEqual(set(root.iterdir()), existing)

        controller.key('p')
        self.assertFalse(source.flag.exists())
        controller.key('y')
        self.assertTrue(source.flag.is_file())
        self.assertEqual(controller.message, 'Watch paused.')
        controller.key('p')
        source.flag.unlink()
        source.flag.touch()
        controller.key('y')
        self.assertTrue(source.flag.is_file())
        self.assertEqual(controller.message, 'Pause state changed. Try again.')
        controller.key('p')
        controller.key('y')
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
        controller.key('\x1b')
        controller.key('up')
        controller.key('\t')
        self.assertFalse(controller.detail)
        self.assertEqual(controller.selected, 0)
        self.assertEqual(controller.rows, [before, row])

    def test_demo_cannot_mutate_and_runs_without_a_checkout(self):
        controller = Controller(None, demo=True)
        controller.update(Snapshot())
        for key in ('p', 'y', ' '):
            controller.key(key)
        controller.frame()
        self.assertEqual(controller.tick, 0)
        for key in (' ', 'd'):
            controller.key(key)
        controller.frame()
        self.assertEqual(controller.tick, 0)
        controller.key('d')
        controller.frame()
        self.assertEqual(controller.tick, 1)
        self.assertFalse(controller.key('q'))

        with patch('local.checkout', side_effect=AssertionError), redirect_stdout(StringIO()) as out:
            self.assertEqual(main(['tui', '--demo']), 0)
        self.assertEqual(out.getvalue().splitlines()[0], 'Simulated shift')
