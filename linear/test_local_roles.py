import asyncio
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from linear_agent import Store
from local import PROJECT, ScopedRunner, main
from local_board import LocalBoard


class LocalRolesTest(unittest.IsolatedAsyncioTestCase):
    async def test_roles_stay_separate_across_concurrent_dispatch(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = Store(root / 'local.sqlite3')
        board = LocalBoard(store, PROJECT)
        builder = board.add('Triage this title', ['src'])
        store.save('DROP TABLE local_assignment')
        board = LocalBoard(store, PROJECT)
        self.assertEqual(board.assignment(builder), ('builder', ''))
        triage = board.add('Build this title', ['tests'], role='triage', log='Fixture log marker')
        board = LocalBoard(store, PROJECT)
        for card in board.read().values():
            self.assertNotIn('log', card)
            self.assertNotIn('role', card)
        self.assertNotIn('Fixture log marker', repr(board.read()))

        pair = asyncio.Barrier(2)

        async def run(event):
            await pair.wait()
            return event['role'], event['log'], event['paths']

        shift = SimpleNamespace(board=board, scopes=board.scopes())
        runner = ScopedRunner(SimpleNamespace(repos={}, revision=None, run=run), shift)
        self.assertEqual(await asyncio.wait_for(asyncio.gather(
            runner.run({'issue': builder, 'role': 'triage', 'log': 'Ignored'}),
            runner.run({'issue': triage, 'role': 'builder'}),
        ), 3), [('builder', '', ['src']), ('triage', 'Fixture log marker', ['tests'])])
        shift.board = SimpleNamespace()
        pair = asyncio.Barrier(1)
        self.assertEqual(await runner.run({'issue': builder}), ('builder', '', ['src']))

    def test_cli_validates_log_flag_and_imports_only_for_triage(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / 'src').mkdir()
        read_log = Mock(return_value='Fixture log marker')
        with (patch('triage.read_log', read_log),
              patch('local.checkout', return_value=(root, root)), patch('local.os.umask'),
              redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err):
            for flags in (['--role', 'triage'], ['--log', 'fixture.log']):
                with self.assertRaises(SystemExit) as caught:
                    main(['add', 'Fixture', '--path', 'tests', *flags])
                self.assertEqual(caught.exception.code, 2)
            triage = ['add', 'Fixture', '--role', 'triage', '--log', 'fixture.log']
            test_path = ['--path', 'tests/test_board.py']
            for paths in (test_path, ['--path', 'src/board.py'], ['--path', 'src', *test_path],
                          ['--path', '../board.py', *test_path]):
                with self.assertRaises(SystemExit) as caught:
                    main(triage + paths)
                self.assertEqual(caught.exception.code, 1)
            read_log.assert_not_called()
            self.assertFalse((root / 'tresor-local').exists())
            self.assertEqual(main(triage + ['--path', 'src/board.py', *test_path]), 0)
            read_log.assert_called_once_with(Path('fixture.log'))
            self.assertEqual(main(['inspect', 'LOCAL-1']), 0)
        self.assertIn('Role: triage', out.getvalue())
        self.assertNotIn('Fixture log marker', out.getvalue() + err.getvalue())
