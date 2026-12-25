"""Offline GraphQL boundary tests for the shared board."""

import copy
import unittest
from uuid import UUID

from factory_board import Board
from linear_agent_worker import WorkerError


def ids(*numbers):
    return tuple(str(UUID(int=n)) for n in numbers)


WORKSPACE, TEAM, PROJECT, APP, OTHER = ids(1, 2, 3, 4, 5)
PARENT, CHILD, BLOCKER, BACKLOG, DONE, HUMAN, M1, M2 = ids(*range(10, 18))


def ref(identifier):
    return {"id": identifier}


def issue(identifier, state=BACKLOG, name="Backlog", parent=None):
    return dict(id=identifier, team=ref(TEAM), project=ref(PROJECT), state=dict(id=state, name=name),
                parent=ref(parent) if parent else None, identifier="LAB-7", title="A task", description=None,
                priority=2, projectMilestone=None, assignee=ref(HUMAN), delegate=ref(APP))


class GraphFixture:
    config = dict(workspace=WORKSPACE, team=TEAM, project=PROJECT)

    def __init__(self):
        self.store = self
        self.viewer = dict(id=APP, app=True, organization=ref(WORKSPACE))
        self.installation = dict(workspace=WORKSPACE, app=APP)
        self.issues = {PARENT: issue(PARENT), BLOCKER: issue(BLOCKER)}
        self.states = [dict(id=BACKLOG, name="Backlog"), dict(id=DONE, name="Done")]
        self.milestones = [dict(id=M2, sortOrder=20), dict(id=M1, sortOrder=10)]
        self.comments, self.relations = {}, {}
        self.writes, self.lose, self.reject = [], set(), set()
        self.repeat_cursor = False
        self.issue_pages = []
        self.tokens = 0

    def one(self, sql):
        assert "FROM installation WHERE singleton=1" in sql, sql
        return self.installation

    def token(self):
        self.tokens += 1
        return f"fixture-{self.tokens}"

    def page(self, rows, after):
        start = int(after or 0)
        more = start + 1 < len(rows) or self.repeat_cursor
        return dict(nodes=rows[start:start + 1], pageInfo=dict(
            hasNextPage=more, endCursor=("1" if self.repeat_cursor else str(start + 1)) if more else None))

    def graph(self, query, variables, token):
        assert token == f"fixture-{self.tokens}"
        op = query.split()[1].split("(")[0]
        identifier, after = variables.get("id"), variables.get("after")
        if op == "BoardViewer":
            return {"viewer": self.viewer}
        if op == "BoardProject":
            assert identifier == PROJECT
            if "projectMilestones(" in query:
                field, rows = "projectMilestones", self.milestones
            else:
                assert variables["team"] == TEAM and "filter:{team:{id:{eq:$team}}}" in query
                field, rows = "issues", list(self.issues.values())
                if 'comments(' in query and 'inverseRelations(' in query:
                    rows = [dict(row, comments=self.page(self.comments.get(row['id'], []), None),
                                 inverseRelations=self.page(self.relations.get(row['id'], []), None)) for row in rows]
            return {"project": dict(id=PROJECT, **{field: self.page(rows, after)})}
        if op == "BoardIssue":
            rows = [self.issues[identifier]] if identifier in self.issues else []
            return {"issues": self.page(rows, None)}
        if op == "BoardIssuePage":
            self.issue_pages.append((identifier, after))
            field, source = ("comments", self.comments) if "comments(" in query else ("inverseRelations", self.relations)
            return {"issue": dict(self.issues[identifier], **{field: self.page(source.get(identifier, []), after)})}
        if op == "BoardStates":
            assert identifier == TEAM
            return {"team": dict(id=TEAM, states=self.page(self.states, after))}
        assert query.startswith("mutation "), query
        data = variables["input"]
        self.writes.append((op, copy.deepcopy(variables)))
        field = {"BoardComment": "commentCreate", "BoardTransition": "issueUpdate", "BoardCreate": "issueCreate",
                 "BoardBlock": "issueRelationCreate"}[op]
        assert field + "(" in query
        if op in self.reject:
            return {field: {"success": False}}
        if op == "BoardComment":
            self.comments.setdefault(data["issueId"], []).append(dict(id=data["id"], body=data["body"]))
        elif op == "BoardTransition":
            self.issues[identifier]["state"] = next(s for s in self.states if s["id"] == data["stateId"])
        elif op == "BoardCreate":
            self.issues[data["id"]] = issue(data["id"], parent=data["parentId"])
        else:
            self.relations.setdefault(data["relatedIssueId"], []).append(
                dict(id=ids(60)[0], type=data["type"], issue=ref(data["issueId"])))
        if op in self.lose:
            self.lose.remove(op)
            raise TimeoutError("fixture committed but lost the response")
        return {field: {"success": True}}


class FactoryBoardTests(unittest.TestCase):
    def setUp(self):
        self.api = GraphFixture()
        self.board = Board(self.api)

    def test_read_paginates_and_normalizes(self):
        a, b, x, y = ids(30, 31, 32, 33)
        self.api.issues[BLOCKER].update(parent=ref(PARENT), projectMilestone=ref(M2))
        self.api.comments[BLOCKER] = [dict(id=a, body="new", createdAt="2026-03-02T00:00:00Z"),
                                      dict(id=b, body="old", createdAt="2026-03-01T00:00:00Z")]
        self.api.relations[BLOCKER] = [dict(id=x, type="related", issue=ref(OTHER)),
                                       dict(id=y, type="blocks", issue=ref(PARENT))]
        rows = self.board.read()
        self.assertEqual(self.board.milestones, [M1, M2])
        self.assertEqual(set(rows), {PARENT, BLOCKER})
        self.assertEqual(rows[BLOCKER], dict(id=BLOCKER, identifier="LAB-7", title="A task",
            description=None, state="Backlog", priority=2, milestone=M2, parent=PARENT, blockers=[PARENT],
            comments=["old", "new"], assignee=HUMAN, delegate=APP))
        self.assertEqual(self.api.issue_pages, [(BLOCKER, '1'), (BLOCKER, '1')])

    def test_read_rejects_bad_pagination_and_scope(self):
        self.api.repeat_cursor = True
        with self.assertRaisesRegex(WorkerError, "cursor"):
            self.board.read()
        self.api.repeat_cursor = False
        self.api.issues[BLOCKER]["team"] = ref(OTHER)
        with self.assertRaisesRegex(WorkerError, "outside"):
            self.board.read()
        self.assertEqual(self.board.milestones, [])

    def test_writes_check_identity_scope_and_milestone(self):
        for field, rejected in (("organization", ref(OTHER)), ("id", OTHER), ("app", False)):
            with self.subTest(field=field):
                before = self.api.viewer[field]
                self.api.viewer[field] = rejected
                with self.assertRaises(WorkerError):
                    self.board.comment(PARENT, "note", "key")
                self.api.viewer[field] = before
        self.api.issues[PARENT]["project"] = ref(OTHER)
        for write in (lambda: self.board.comment(PARENT, "note", "key"),
                      lambda: self.board.transition(PARENT, "Backlog", "Done"),
                      lambda: self.board.block(BLOCKER, PARENT),
                      lambda: self.board.block(PARENT, BLOCKER),
                      lambda: self.board.create(CHILD, "new", "details", PARENT, M1, 1)):
            with self.assertRaises(WorkerError):
                write()
        self.api.issues[PARENT]["project"] = ref(PROJECT)
        with self.assertRaises(WorkerError):
            self.board.create(CHILD, "new", "details", PARENT, OTHER, 1)
        self.assertEqual(self.api.writes, [])

    def test_committed_writes_reconcile_and_replay_without_mutation(self):
        self.api.lose = {"BoardComment", "BoardTransition", "BoardCreate", "BoardBlock"}
        for _ in range(2):
            board = Board(self.api)
            board.comment(PARENT, "note", "stable-key")
            board.transition(PARENT, "Backlog", "Done")
            board.create(CHILD, "child", "details", PARENT, M1, 1)
            board.block(CHILD, BLOCKER)
        self.assertEqual([op for op, _ in self.api.writes],
                         ["BoardComment", "BoardTransition", "BoardCreate", "BoardBlock"])
        comment, transition, create, block = [variables for _, variables in self.api.writes]
        self.assertEqual(UUID(comment["input"]["id"]).version, 5)
        self.assertEqual(transition, dict(id=PARENT, input=dict(stateId=DONE)))
        self.assertEqual(create["input"], dict(id=CHILD, parentId=PARENT, projectMilestoneId=M1, stateId=BACKLOG,
            projectId=PROJECT, teamId=TEAM, priority=1, title="child", description="details"))
        self.assertEqual(block["input"], dict(type="blocks", issueId=BLOCKER, relatedIssueId=CHILD))

    def test_transition_preserves_human_state_and_fails_on_unconfirmed_write(self):
        manual = dict(id=ids(80)[0], name="Human review")
        self.api.issues[PARENT]["state"] = manual
        with self.assertRaisesRegex(WorkerError, "state changed"):
            self.board.transition(PARENT, "Backlog", "Done")
        self.assertEqual(self.api.writes, [])
        self.api.reject.add("BoardTransition")
        with self.assertRaisesRegex(WorkerError, "did not confirm"):
            self.board.transition(PARENT, "Human review", "Done")
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(self.api.issues[PARENT]["state"], manual)


if __name__ == "__main__":
    unittest.main()
