from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from demo import DemoBoard
from factory import Shift
from factory_board import Board
from factory_claims import Claims
from factory_final import fingerprint
from factory_publish import schema
from linear_agent import Store
from linear_agent_worker import WorkerError
from test_factory_board import GraphFixture, OTHER, PARENT, PROJECT, TEAM


class SummaryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.board = DemoBoard()
        self.goal, self.a, self.b = map(self.board.add, ('LAB-1', 'LAB-2', 'LAB-3'))
        self.board.cards[self.b]['milestone'] = None
        self.board.issue_links = {issue: f'https://linear.app/fixture/issue/{card["identifier"]}'
                                  for issue, card in self.board.cards.items()}
        self.updates, self.summary_calls = [], []
        self.unavailable = False
        comment = self.board.comment

        def update(body, key, *, health):
            if self.unavailable:
                raise WorkerError('Fixture response')
            self.updates.append(body)

        def record(issue, body, key):
            if body.startswith('Grandmaster\n'):
                self.summary_calls.append(key)
            comment(issue, body, key)

        self.board.comment, self.board.project_update = record, update

    def shift(self, *, enabled=True):
        return Shift(self.board, Claims(Store(self.root / 'db'), 'fixture'), None, self.root,
                     dict(goal=self.goal, repository='fixture/code', workers=2, turn_limit=10,
                          tasks={self.a: ['a'], self.b: ['b']}, project_updates=enabled))

    def scan(self, shift):
        with shift.leadership():
            cards = self.board.read()
            shift.summarize(cards, shift.queue(cards, reporting=True)[1])
        return next(body for body in reversed(self.board.cards[self.goal]['comments'])
                    if body.startswith('Grandmaster\n')) if self.summary_calls else None

    def test_goal_summary_retries_after_owner_lookup_recovers(self):
        shift = self.shift()

        def unavailable(issue):
            raise WorkerError('Fixture owner lookup unavailable.')

        shift.reporter._owner = unavailable
        self.assertIsNone(self.scan(shift))
        store = shift.claims.store
        self.assertFalse(store.one("SELECT delivered FROM factory_summary WHERE channel='goal'")['delivered'])
        self.assertIsNone(store.one('SELECT * FROM factory_report WHERE issue=?', self.goal))

        legacy = store.one("SELECT digest, generation FROM factory_summary WHERE channel='goal'")
        old_key = f'status:fixture:{self.goal}:summary:{self.goal}:goal:{legacy["generation"]}:{legacy["digest"]}'
        store.save('INSERT INTO factory_report(project,issue,key,body) VALUES(?,?,?,?)',
                   'fixture', self.goal, old_key, 'Superseded fixture summary')
        store.save("UPDATE factory_summary SET delivered=1 WHERE channel='goal'")
        self.board.cards[self.goal]['assignee'] = 'fixture-new-owner'
        notes = self.scan(self.shift())
        self.assertIn('**Next**', notes)
        self.assertNotIn('fixture-new-owner', notes)
        self.assertEqual(self.scan(self.shift()), notes)
        self.assertEqual(len(self.summary_calls), 1)
        self.assertNotEqual(self.summary_calls[0], old_key)
        self.assertIsNone(store.one('SELECT * FROM factory_report WHERE issue=?', self.goal))

    def test_goal_summary_replaces_pending_snapshot_without_replaying_it(self):
        shift = self.shift()
        comment = self.board.comment
        attempts = []

        def unavailable(issue, body, key):
            attempts.append(key)
            raise WorkerError('Fixture delivery unavailable.')

        self.board.comment = unavailable
        self.assertIsNone(self.scan(shift))
        self.assertEqual(len(attempts), 1)
        self.board.comment = comment
        self.board.cards[self.goal]['assignee'] = 'fixture-new-owner'
        shift.reporter.flush()
        self.assertIsNone(self.scan(self.shift()))
        self.board.cards[self.a]['priority'] = 1
        self.assertIn('priority 1', self.scan(self.shift()))
        self.assertEqual(len(self.summary_calls), 1)
        self.assertNotEqual(self.summary_calls[0], attempts[0])
        self.assertIsNone(shift.claims.store.one('SELECT * FROM factory_report WHERE issue=?', self.goal))

    def test_goal_summary_reuses_key_if_post_commits_but_confirmation_is_lost(self):
        shift = self.shift()
        comment = self.board.comment

        def lose_response(issue, body, key):
            comment(issue, body, key)
            raise TimeoutError('Fixture lost response.')

        self.board.comment = lose_response
        original = self.scan(shift)
        self.assertFalse(shift.claims.store.one("SELECT delivered FROM factory_summary WHERE channel='goal'")['delivered'])
        self.board.comment = comment
        self.assertEqual(self.scan(self.shift()), original)
        self.assertEqual(len(self.summary_calls), 2)
        self.assertEqual(self.summary_calls[0], self.summary_calls[1])
        self.assertEqual(self.board.cards[self.goal]['comments'], [original])

    def test_scoped_replay_progress_blocker_reassignment_review_and_completion(self):
        shift = self.shift()
        self.board.cards[self.a]['priority'] = 1
        initial = self.scan(shift)
        self.assertIn('[LAB-2](https://linear.app/fixture/issue/LAB-2)', initial)
        self.assertIn('priority 1', initial)
        original_count = len(self.summary_calls)
        self.board.cards[self.goal]['comments'].append('Fixture human comment')
        self.assertEqual(self.scan(self.shift()), initial)
        self.assertEqual(len(self.summary_calls), original_count)

        run = shift.claims.acquire(self.a, 'worker-1', 60)
        self.board.transition(self.a, 'Todo', 'In Progress')
        shift._note_step(self.board.read()[self.a], run, 'Reading the repository.')
        self.board.block(self.b, self.a)
        active = self.scan(shift)
        self.assertIn('worker-1 · Reading the repository. · updated ', active)
        self.assertIn('waiting on [LAB-2]', active)
        self.assertNotIn(run, active)
        self.assertNotIn('Fixture human comment', active)

        self.board.cards[self.a]['assignee'] = 'fixture-assignee'
        reassigned = self.scan(shift)
        self.assertIn('unconfirmed', reassigned)
        self.assertNotIn('worker-1', reassigned)
        self.assertNotIn('fixture-assignee', reassigned)
        shift.claims.store.save('UPDATE factory_claim SET expires=0 WHERE run=?', run)
        self.assertIn('stale', self.scan(shift))
        shift.claims.reconcile(self.a, run)
        self.board.transition(self.a, 'In Progress', 'In Review')
        store = shift.claims.store
        schema(store)
        store.save('INSERT INTO factory_result VALUES (?,?,?,?,?,?,?,?,?)', 'fixture', self.goal, 'fixture/code',
                   self.a, run, 'fixture-base', fingerprint(self.board.cards[self.a]), 'completed', 'fixture-artifact')
        store.save('''INSERT INTO factory_promotion(project, issue, run, artifact_id, upstream, fork, branch,
            revision, ref, url, complete) VALUES (?,?,?,?,?,?,?,?,?,?,1)''', 'fixture', self.a, run, 'fixture-artifact',
                   'fixture/code', 'fixture/fork', 'main', 'fixture-base', 'fixture-ref',
                   'https://github.com/fixture/code/pull/1')
        self.assertIn('human reviewer; [private draft](https://github.com/fixture/code/pull/1)', self.scan(shift))
        self.board.transition(self.a, 'In Review', 'Done')
        self.scan(shift)
        self.assertTrue(any('Milestone 1: 1/1 done' in update for update in self.updates))
        self.assertTrue(any('Unresolved decisions' in update and 'human reviewer' in update
                            for update in self.updates))
        totals = len(self.summary_calls), len(self.updates)
        self.scan(self.shift())
        self.assertEqual((len(self.summary_calls), len(self.updates)), totals)

    def test_manual_project_update_when_disabled_or_unavailable(self):
        self.assertIn('Project update (manual)', self.scan(self.shift(enabled=False)))
        self.assertFalse(self.updates)
        self.unavailable = True
        self.assertIn('Project update (manual)', self.scan(self.shift()))
        self.assertFalse(self.updates)


class ProjectGraphTest(unittest.TestCase):
    def test_explicit_private_scope_and_lost_response_replay(self):
        class Fixture(GraphFixture):
            config = GraphFixture.config | {'factory': {}}
            teams = []

            def graph(self, query, variables, token):
                if 'teams(' in query or 'projectUpdates(' in query:
                    assert variables['id'] == PROJECT
                    field = 'teams' if 'teams(' in query else 'projectUpdates'
                    rows = self.teams if field == 'teams' else self.writes
                    return {'project': {'id': PROJECT, field: self.page(rows, variables['after'])}}
                if 'projectUpdateCreate(' in query:
                    self.writes.append(variables['input'])
                    raise TimeoutError('Fixture lost response')
                return super().graph(query, variables, token)

        api = Fixture()
        api.issues[PARENT]['url'] = 'https://linear.app/fixture/issue/LAB-7/unpublished-fixture-description'
        board = Board(api)
        board.read()
        self.assertEqual(board.issue_links, {PARENT: 'https://linear.app/fixture/issue/LAB-7'})
        with self.assertRaises(WorkerError):
            board.project_update('Fixed status.', 'fixture', health='atRisk')
        api.config['factory']['project_updates'] = True
        private_team = dict(id=TEAM, private=True)
        for teams in ([dict(id=TEAM, private=False)], [private_team, dict(id=OTHER, private=True)]):
            api.teams = teams
            with self.assertRaises(WorkerError):
                board.project_update('Fixed status.', 'fixture', health='atRisk')
        self.assertEqual(api.writes, [])
        api.teams = [private_team]
        for _ in range(2):
            Board(api).project_update('Fixed status.', 'fixture', health='atRisk')
        self.assertEqual(len(api.writes), 1)
        self.assertEqual({k: v for k, v in api.writes[0].items() if k != 'id'},
                         dict(projectId=PROJECT, body='Fixed status.', health='atRisk'))
