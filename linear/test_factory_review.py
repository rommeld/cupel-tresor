"""Offline coverage for independent review before publication."""

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from linear_agent_worker import ACP, Publisher, Runner, Stopped, WorkerError


MARKER = "SYNTHETIC_REVIEW_MARKER"
PASS = ("VERDICT: PASS\nEvidence: README.md changes blue to green and becomes executable; "
        f"old.txt is removed and new.bin contains ff 00. {MARKER}")


class FixtureWorker:
    def __init__(self):
        self.connections = []
        self.sessions = []
        self.review_answer = PASS
        self.review_stop = "end_turn"
        self.on_review = lambda: None

    @asynccontextmanager
    async def connect(self, checkout, state, edit):
        self.connections.append((checkout, state, edit))
        stdout = asyncio.StreamReader()
        identifier = str(len(self.connections))

        def emit(message):
            stdout.feed_data((json.dumps(message) + "\n").encode())

        async def drain():
            pass

        def write(raw):
            message = json.loads(raw)
            method, params = message["method"], message["params"]
            if method == "initialize":
                result = {"protocolVersion": 1}
            elif method == "session/new":
                self.sessions.append(identifier)
                result = {"sessionId": identifier}
            elif method == "session/prompt" and params["sessionId"] == identifier:
                if edit:
                    (checkout / "README.md").write_bytes(b"green\n")
                    (checkout / "README.md").chmod(0o755)
                    (checkout / "old.txt").unlink()
                    (checkout / "new.bin").write_bytes(b"\xff\0")
                    answer, stop = "Edited.", "end_turn"
                else:
                    self.prompt = params["prompt"][0]["text"]
                    self.manifest = json.loads((checkout / "changes.json").read_bytes())
                    self.before = (checkout / "base" / "README.md").read_bytes()
                    self.after = (checkout / "proposed" / "README.md").read_bytes()
                    self.binary = (checkout / "proposed" / "new.bin").read_bytes()
                    self.on_review()
                    answer, stop = self.review_answer, self.review_stop
                for start in range(0, len(answer), 97):
                    emit({"method": "session/update", "params": {"update": {
                        "sessionUpdate": "agent_message_chunk", "content": {
                            "type": "text", "text": answer[start:start + 97]}}}})
                result = {"stopReason": stop}
            else:
                raise AssertionError(f"Unexpected ACP request: {method}")
            emit({"id": message["id"], "result": result})

        yield ACP(SimpleNamespace(stdin=SimpleNamespace(write=write, drain=drain), stdout=stdout))


class FixturePublisher(Publisher):
    def __init__(self, revision):
        super().__init__("fixture-upstream", "fixture-fork")
        self.revision = revision
        self.writes = []

    def api(self, repo, suffix, token, body=None):
        if body is not None:
            self.writes.append((suffix, body))
        match suffix:
            case "" if repo == "bot/code":
                return {"fork": True, "private": True, "parent": {"full_name": "team/code"}}
            case "":
                return {"private": True, "default_branch": "main"}
            case "/git/ref/heads/main":
                return {"object": {"sha": self.revision}}
            case "/pulls":
                return {"html_url": "https://github.com/team/code/pull/42"}
            case _:
                return {"sha": "fixture-tree", "tree": {"sha": "fixture-base-tree"}}


class ReviewTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = self.root / "source"
        source.mkdir()
        (source / "README.md").write_bytes(b"blue\n")
        (source / "old.txt").write_bytes(b"remove me\n")
        for args in (("init", "-b", "main"), ("add", "."), ("commit", "-m", "Fixture")):
            subprocess.run(["git", "-C", str(source), "-c", "user.name=Fixture",
                "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                "-c", f"core.hooksPath={os.devnull}", *args], check=True, capture_output=True)
        self.repos = {"team/code": {"mirror": source / ".git", "branch": "main",
                                  "github": "team/code", "fork": "bot/code"}}
        self.worker = FixtureWorker()
        self.runner = Runner(self.root, self.worker, self.repos, review=True)
        self.revision = self.runner.revision(self.repos["team/code"])
        self.publisher = self.runner.publisher = FixturePublisher(self.revision)
        self.event = {"key": "event", "text": "Update the color"}

    async def run_implement(self, authorize, cancelled=lambda: False):
        return await self.runner.run(self.event, "team/code", self.revision, "previous-session",
                                     lambda _: self.fail("Remembered an implementation session"),
                                     cancelled, authorize_publish=authorize)

    async def test_propose_reviews_exact_entries_without_publishing(self):
        entries, review = await self.runner.propose(self.event, "team/code", self.revision, lambda: False)
        self.assertEqual(entries, [("README.md", "100755", b"green\n"),
                                   ("new.bin", "100644", b"\xff\0"), ("old.txt", "100644", None)])
        self.assertEqual(self.worker.manifest, [
            {"path": path, "mode": mode, "deleted": data is None} for path, mode, data in entries])
        self.assertEqual((self.worker.before, self.worker.after, self.worker.binary),
                         (b"blue\n", b"green\n", b"\xff\0"))
        self.assertIn(self.revision, self.worker.prompt)
        self.assertNotIn(MARKER, f"{review}")
        self.assertEqual(review.evidence, PASS)
        self.assertEqual(self.worker.sessions, ["1", "2"])
        editor, reviewer = self.worker.connections
        self.assertEqual((editor[2], reviewer[2]), (True, False))
        self.assertNotEqual(editor[0], reviewer[0])
        self.assertNotEqual(editor[1], reviewer[1])
        self.assertEqual(self.publisher.writes, [])

    async def test_handoff_uses_only_metadata_and_rechecks_after_review(self):
        delegated = False
        checked = []

        def reviewed():
            nonlocal delegated
            delegated = True

        def authorize():
            self.assertTrue(delegated)
            self.assertEqual(self.publisher.writes, [])
            checked.append(True)

        self.worker.on_review = reviewed
        answer, url = await self.run_implement(authorize)
        self.assertEqual(checked, [True])
        self.assertIn(url, answer)
        route, draft = self.publisher.writes[-1]
        self.assertEqual(route, "/pulls")
        self.assertTrue(draft["draft"])
        for handoff in (answer, draft["body"]):
            for private in (MARKER, "README.md", "old.txt", "new.bin"):
                self.assertNotIn(private, handoff)
            for metadata in (self.revision, "Changed files: 3", "Independent review: PASS"):
                self.assertIn(metadata, handoff)

    async def test_review_fails_closed_before_authorization_or_writes(self):
        for answer, stop in (("Looks good", "end_turn"), ("VERDICT: PASS", "end_turn"),
                             (PASS.replace("PASS", "REJECT"), "end_turn"),
                             (PASS + "\nVERDICT: REJECT", "end_turn"),
                             (PASS, "max_tokens"), (PASS.ljust(16000) + "incomplete", "end_turn")):
            with self.subTest(answer=answer[:80], stop=stop):
                self.worker.review_answer, self.worker.review_stop = answer, stop
                with self.assertRaises(WorkerError):
                    await self.run_implement(lambda: self.fail("Authorized without a complete PASS"))
                self.assertEqual(self.publisher.writes, [])

    async def test_cancellation_and_revocation_after_review_prevent_writes(self):
        stopped = False

        def stop():
            nonlocal stopped
            stopped = True

        self.worker.on_review = stop
        with self.assertRaises(Stopped):
            await self.run_implement(lambda: self.fail("Authorized after stop"), lambda: stopped)

        def revoked():
            raise WorkerError("delegation revoked")

        with self.assertRaisesRegex(WorkerError, "delegation revoked"):
            await self.run_implement(revoked)
        self.assertEqual(self.publisher.writes, [])

    async def test_default_does_not_run_review(self):
        self.runner = Runner(self.root, self.worker, self.repos, self.publisher)
        answer, _ = await self.run_implement(lambda: None)
        self.assertEqual(self.worker.sessions, ["1"])
        self.assertIn("Independent review: not run", answer)
