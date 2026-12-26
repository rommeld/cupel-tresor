"""Offline reconstruction using the existing paginated GraphQL boundary fixture."""

from copy import deepcopy
import io
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from factory_board import Board
from floor import LocalData, Snapshot
from linear_agent import Store
from local import PROJECT as LOCAL_PROJECT
from local_board import LocalBoard
from startup_board import reconstruct
from test_factory_board import (GraphFixture, WORKSPACE, TEAM, PROJECT, OTHER,
                                PARENT, CHILD, BLOCKER, HUMAN, APP, M1, M2, ids, issue, ref)


class StartupBoardTests(unittest.TestCase):
    def setUp(self):
        self.api = GraphFixture()
        self.board = Board(self.api)
        self.scope = dict(workspace=WORKSPACE, team=TEAM, project=PROJECT, goal=PARENT)

    def read(self, **kwargs):
        return reconstruct(self.scope, board=self.board, **kwargs)

    def test_paginated_reconstruction_preserves_correction_and_cancellation(self):
        missing = ids(90)[0]
        self.api.issues[CHILD] = issue(CHILD, name='Canceled', parent=PARENT)
        self.api.issues[BLOCKER].update(parent=ref(PARENT), projectMilestone=ref(M2))
        self.api.comments[BLOCKER] = [
            dict(id=ids(30)[0], body='Human correction: do not dispatch', createdAt='2026-03-02T00:00:00Z'),
            dict(id=ids(31)[0], body='Earlier handoff; proceed', createdAt='2026-03-01T00:00:00Z')]
        self.api.relations[BLOCKER] = [
            dict(id=ids(32)[0], type='blocks', issue=ref(PARENT)),
            dict(id=ids(33)[0], type='blocks', issue=ref(missing))]
        before = deepcopy(self.api.issues)
        local = Snapshot([dict(id='LOCAL-1', state='Todo')], token=((), None))
        with patch('subprocess.Popen', side_effect=AssertionError), redirect_stdout(io.StringIO()) as out:
            result = self.read(local_snapshot=local)
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(result.scope, self.scope)
        self.assertEqual((result.board_status, result.goal_status), ('observed', 'observed'))
        self.assertEqual(result.milestones, (M1, M2))
        self.assertEqual(set(result.open_issues), {PARENT, BLOCKER})
        self.assertEqual(result.cards[CHILD]['state'], 'Canceled')
        self.assertEqual(result.cards[BLOCKER]['assignee'], HUMAN)
        self.assertEqual(result.cards[BLOCKER]['delegate'], APP)
        self.assertEqual(result.latest_context[BLOCKER], 'Human correction: do not dispatch')
        self.assertEqual(result.unresolved, {BLOCKER: {PARENT: 'Backlog', missing: None}})
        self.assertEqual(result.local_states, {'Todo': 1})
        self.assertIn('no identity mapping', result.comparison)
        self.assertIn('unknown', result.handoffs)
        self.assertIn('unknown', result.decisions)
        self.assertNotIn('Human correction', repr(result))
        self.assertEqual(self.api.issues, before)
        self.assertEqual(self.api.writes, [])
        self.assertEqual(len(self.api.issue_pages), 2)

    def test_unrelated_project_or_incomplete_page_is_unknown_not_empty(self):
        for failure in ('project', 'pagination'):
            with self.subTest(failure=failure):
                self.api.issues[BLOCKER]['project'] = ref(OTHER if failure == 'project' else PROJECT)
                self.api.repeat_cursor = failure == 'pagination'
                result = self.read()
                self.assertEqual(result.board_status, 'unknown')
                self.assertIsNone(result.open_issues)
                self.assertIsNone(result.milestones)
                self.assertIsNone(result.cards)
                self.assertEqual(self.api.writes, [])

    def test_configured_scope_must_match_before_read(self):
        for key in ('workspace', 'team', 'project'):
            with self.subTest(key=key), patch.object(self.board, key, OTHER), \
                    patch.object(self.board, 'read') as read:
                self.assertEqual(self.read().board_status, 'unknown')
                read.assert_not_called()

    def test_absent_goal_and_resolved_dependency(self):
        self.api.issues[BLOCKER]['state']['name'] = 'Done'
        self.api.relations[PARENT] = [dict(id=ids(32)[0], type='blocks', issue=ref(BLOCKER))]
        self.scope['goal'] = CHILD
        result = self.read()
        self.assertEqual(result.goal_status, 'unknown')
        self.assertEqual(result.unresolved, {})
        self.assertEqual(result.open_issues, (PARENT,))

    def test_missing_sources_and_stale_reader_data_remain_unknown(self):
        with patch('subprocess.Popen', side_effect=AssertionError), \
                patch('socket.socket', side_effect=AssertionError):
            result = reconstruct(self.scope)
        self.assertEqual(result.board_status, 'unknown')
        self.assertEqual(result.local_status, 'unknown')
        self.read()
        with patch.object(self.board, 'read', side_effect=RuntimeError('private body')):
            result = self.read(local_snapshot=Snapshot([], token=((), None), message='incomplete'))
        self.assertIsNone(result.milestones)
        self.assertEqual(result.local_status, 'unknown')
        self.assertNotIn('private body', repr(result))

    def test_observed_empty_is_distinct_from_unknown(self):
        self.api.issues.clear()
        result = self.read(local_snapshot=Snapshot([], token=((), None)))
        self.assertEqual(result.board_status, 'observed')
        self.assertEqual(result.open_issues, ())
        self.assertEqual(result.local_states, {})
        self.assertEqual(result.local_status, 'observed')

    def test_incomplete_local_snapshot_does_not_hide_board(self):
        result = self.read(local_snapshot=Snapshot([{'state': None}], token=((), None)))
        self.assertEqual(result.local_status, 'unknown')
        self.assertIsNone(result.local_states)
        self.assertEqual(result.board_status, 'observed')

    def test_durable_local_queue_remains_separate_and_unchanged(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'queue'
            root.mkdir(mode=0o700)
            local = LocalBoard(Store(root / 'local.sqlite3'), LOCAL_PROJECT)
            local.add('Private local task', ['src'])

            def files():
                return {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                        for p in root.iterdir() if p.is_file()}

            before = files()
            with patch('subprocess.Popen', side_effect=AssertionError), \
                    patch('socket.socket', side_effect=AssertionError):
                snapshot = LocalData(root, LOCAL_PROJECT).read(immutable=True)
                result = self.read(local_snapshot=snapshot)
            self.assertEqual(result.local_status, 'observed')
            self.assertEqual(result.local_states, {'Todo': 1})
            self.assertIn('no identity mapping', result.comparison)
            self.assertNotIn('Private local task', repr(result))
            self.assertEqual(files(), before)


if __name__ == '__main__':
    unittest.main()
