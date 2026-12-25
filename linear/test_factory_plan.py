"""Offline tests for the planning and apply boundary."""

from copy import deepcopy
import json
import unittest

from factory_plan import apply_plan, parse_plan, plan_prompt


GOAL = "00000000-0000-0000-0000-000000000001"
MILESTONE = "00000000-0000-0000-0000-000000000002"
REPO = "team/repo"


def task(key, *dependencies, **changes):
    return {"key": key, "title": key, "description": f"Implement {key}.\nAcceptance test: run unittest",
            "priority": 3, "milestone": MILESTONE, "paths": [f"src/{key}.py"],
            "depends_on": list(dependencies)} | changes


class Interrupted(Exception):
    pass


class FakeBoard:
    def __init__(self, interrupt_after=None):
        self.issues = {GOAL: {"id": GOAL, "title": "Human goal"}}
        self.writes = []
        self.interrupt_after = interrupt_after

    def read(self):
        return deepcopy(self.issues)

    def record(self, operation, issue_id):
        self.writes.append((operation, issue_id))
        if len(self.writes) == self.interrupt_after:
            raise Interrupted

    def create(self, issue_id, title, description, parent, milestone, priority):
        assert issue_id not in self.issues and parent in self.issues
        self.issues[issue_id] = dict(id=issue_id, title=title, description=description, parent=parent,
                                    milestone=milestone, priority=priority, state="Backlog",
                                    blockers=[], comments=[], assignee=None, delegate=None)
        self.record("create", issue_id)

    def block(self, issue_id, blocker_id):
        assert blocker_id in self.issues and blocker_id not in self.issues[issue_id]["blockers"]
        self.issues[issue_id]["blockers"].append(blocker_id)
        self.record("block", issue_id)

    def transition(self, issue_id, expected_state, new_state):
        assert self.issues[issue_id]["state"] == expected_state
        self.issues[issue_id]["state"] = new_state
        self.record("transition", issue_id)


class FactoryPlanTest(unittest.TestCase):
    def parse(self, tasks, repo=REPO):
        return parse_plan(json.dumps({"repo": repo, "tasks": tasks}), REPO, [MILESTONE])

    def test_validate_proposal(self):
        tasks = [task("second", "first"), task("first")]
        self.assertEqual(self.parse(tasks), tasks)
        self.assertEqual(self.parse([]), [])
        invalid = [
            [task(str(i)) for i in range(11)],
            [task("one", "one")], [task("one", "two"), task("two", "one")],
            [task("one", "missing")], [task("one"), task("one")], [task("One!")],
            [task("one", title="\n ")], [task("one", description="No test")],
            [task("one", description="Acceptance test: \nNot on the same line")],
            [task("one", priority=True)], [task("one", priority=5)],
            [task("one", milestone="not a UUID")], [task("one", milestone=GOAL)],
            [task("one", paths=[])], [task("one", paths="src/one.py")],
        ] + [[task("one", paths=[path])] for path in (
            "/src", "C:/src", "src\\one.py", "src/../one.py", "src//one.py", ".", "src/*", ".git/config"
        )]
        for bad in invalid:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.parse(bad)
        with self.assertRaises(ValueError):
            self.parse(tasks, repo="other/repo")
        with self.assertRaises(ValueError):
            parse_plan('{"repo":"wrong","repo":"team/repo","tasks":[]}', REPO, [MILESTONE])

    def test_apply_recovers_after_each_write_without_replaying_it(self):
        # Two prerequisites exercise recovery from a partially written blocker list.
        tasks = self.parse([task("combined", "core", "support"), task("support"), task("core")])
        goal = {"id": GOAL, "title": "Human goal"}
        prompt = plan_prompt(goal, REPO, [goal], [MILESTONE])
        self.assertEqual(json.loads(prompt.split("Input data (JSON):\n", 1)[1]),
                         {"goal": goal, "repo": REPO, "issues": [goal], "milestones": [MILESTONE]})
        expected = FakeBoard()
        scopes = apply_plan(expected, goal, tasks)
        ids = {paths[0]: issue_id for issue_id, paths in scopes.items()}
        self.assertEqual(set(ids), {"src/core.py", "src/support.py", "src/combined.py"})
        combined, core, support = (ids[f"src/{key}.py"] for key in ("combined", "core", "support"))
        self.assertEqual(expected.issues[combined]["blockers"], [core, support])
        self.assertEqual([expected.issues[i]["state"] for i in (combined, core, support)],
                         ["Backlog", "Todo", "Todo"])
        self.assertEqual(expected.issues[GOAL], goal)
        for n in range(1, len(expected.writes) + 1):
            with self.subTest(interrupt_after=n):
                board = FakeBoard(interrupt_after=n)
                with self.assertRaises(Interrupted):
                    apply_plan(board, goal, tasks)
                self.assertEqual(apply_plan(board, goal, tasks), scopes)
                self.assertEqual(apply_plan(board, goal, tasks), scopes)
                self.assertEqual(board.issues, expected.issues)
                self.assertEqual(board.writes, expected.writes)

    def test_recovery_skips_observable_human_edits(self):
        tasks = [task("one")]
        for edit in ({"title": "Human title"}, {"state": "In Progress"}, {"comments": ["Keep in backlog"]},
                     {"assignee": GOAL}, {"delegate": GOAL}, {"blockers": [GOAL]}):
            with self.subTest(edit=edit):
                board = FakeBoard(interrupt_after=1)
                with self.assertRaises(Interrupted):
                    apply_plan(board, board.issues[GOAL], tasks)
                issue_id = board.writes[0][1]
                board.issues[issue_id].update(edit)
                before = board.read()
                self.assertEqual(apply_plan(board, board.issues[GOAL], tasks), {})
                self.assertEqual(board.read(), before)
                self.assertEqual(board.writes, [("create", issue_id)])

    def test_id_conflict_fails_before_any_write(self):
        board = FakeBoard()
        goal = board.issues[GOAL]
        issue_id, = apply_plan(board, goal, [task("collision")])
        board.issues[issue_id]["parent"] = None
        before = board.read()
        writes = list(board.writes)
        with self.assertRaisesRegex(ValueError, "ID conflict"):
            apply_plan(board, goal, [task("new"), task("collision")])
        self.assertEqual(board.read(), before)
        self.assertEqual(board.writes, writes)


if __name__ == "__main__":
    unittest.main()
