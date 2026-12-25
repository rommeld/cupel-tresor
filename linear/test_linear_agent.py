"""Tresor's Linear bridge tests with local delivery, inference, and GitHub fixtures."""

import asyncio
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import uuid

from linear_agent import ACK, Bridge, Linear, LinearGraphError, Reauthorize, Reject, Store, handler, serve
from linear_agent_worker import ACP, Publisher, Runner, Stopped, WorkerError, changes_between
from linear_preflight import main as preflight


def uid():
    return str(uuid.uuid4())


@contextmanager
def http_server(handler_class):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler_class) as http:
        thread = threading.Thread(target=http.serve_forever)
        thread.start()
        try:
            yield http
        finally:
            http.shutdown()
            thread.join()


def deliver(http, client, workspace, app, session, user, action, *, body="", stop=False,
            valid=True, activity_id=None, organization=None, age=0):
    payload = {"type": "AgentSessionEvent", "action": action, "oauthClientId": client,
        "organizationId": organization or workspace, "appUserId": app, "webhookTimestamp": time.time()*1000-age,
        "agentSession": {"id": session, "appUserId": app, "organizationId": workspace}}
    if action == "created":
        payload["promptContext"] = body
    else:
        payload["agentActivity"] = {"id": activity_id or uid(), "agentSessionId": session, "userId": user,
            "content": {"type": "prompt", "body": body}, "signal": "stop" if stop else None}
    raw = json.dumps(payload).encode()
    request = urllib.request.Request(f"http://127.0.0.1:{http.server_port}/linear/webhook", data=raw,
        headers={"Linear-Signature": hmac.digest(b"fixture-only" if valid else b"other", raw, "sha256").hex()})
    with urllib.request.urlopen(request, timeout=4) as response:
        return response.status


def status(*args, **kwargs):
    try:
        return deliver(*args, **kwargs)
    except urllib.error.HTTPError as error:
        with error:
            return error.code


async def until(predicate):
    async with asyncio.timeout(12):
        while not predicate():
            await asyncio.sleep(0.01)


class ActivitySink:
    def __init__(self, workspace):
        self.activities = []
        self.links = []
        self.config = {"client_id": uid(), "workspace": workspace}
        self.delegation = True

    def activity(self, session, key, kind, body):
        self.activities.append((session, key, kind, body))

    def delegated(self, session):
        if isinstance(self.delegation, Exception):
            raise self.delegation
        return self.delegation

    def link(self, session, url):
        self.links.append((session, url))


class OAuthTest(unittest.TestCase):
    def test_restart_rejects_the_previous_workspaces_database(self):
        workspace, app, session, user, client = (uid() for _ in range(5))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "bridge.db"
            original = Store(path)
            original.save("INSERT INTO installation VALUES(1,?,?,?)", workspace, app,
                          json.dumps({"access_token": "fixture", "expires": time.time() + 3600}))
            original.admit(session, "created", None, "old work", f"created-{session}")
            restarted = Store(path)
            config = {"workspace": uid(), "client_id": client}
            linear = Linear(restarted, config, "fixture")
            with http_server(handler(restarted, linear, b"fixture-only")) as http:
                self.assertEqual(status(http, client, workspace, app, uid(), user, "created"), 403)
            with self.assertRaises(Reauthorize):
                linear.token()
            with self.assertRaisesRegex(ValueError, "workspace"):
                serve(root, config, restarted, linear)
            self.assertEqual(restarted.one("SELECT count(*) AS n FROM event")["n"], 1)
            self.assertEqual(restarted.one("SELECT state FROM event")["state"], "queued")

    def test_oauth_state_is_one_use_and_rotated_token_is_saved(self):
        class FakeLinear(Linear):
            def exchange(self, **params):
                exchanges.append(params)
                return {"access_token": "fixture", "refresh_token": "rotated", "expires": time.time() + 3600}

            def graph(self, *_):
                return {"viewer": {"id": app, "app": True, "organization": {"id": organization}}}

        exchanges = []
        organization, app = uid(), uid()
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "test.db")
            linear = FakeLinear(store, {"workspace": organization, "client_id": uid(), "redirect_uri":
                "https://bridge.test/linear/oauth/callback"}, "synthetic")
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(linear.authorize()).query)
            self.assertEqual(query["actor"], ["app"])
            with self.assertRaises(Reject):
                linear.install("wrong", "code")
            linear.install(query["state"][0], "code")
            with self.assertRaises(Reject):
                linear.install(query["state"][0], "again")
            saved = store.one("SELECT * FROM installation")
            self.assertEqual((saved["workspace"], saved["app"]), (organization, app))
            store.save("UPDATE installation SET token=?", json.dumps({"expires": 0, "refresh_token": "expired"}))
            self.assertEqual(linear.token(), "fixture")
            self.assertEqual(exchanges[-1], {"grant_type": "refresh_token", "refresh_token": "expired"})
            self.assertEqual(json.loads(store.one("SELECT token FROM installation")["token"])["refresh_token"], "rotated")


class PublisherTest(unittest.TestCase):
    def test_only_a_fork_ref_and_draft_pr_are_written(self):
        class FakePublisher(Publisher):
            def api(self, repo, path, token, body=None):
                if body is not None:
                    writes.append((repo, path, token, body))
                match path:
                    case "" if repo == "bot/code":
                        return {"fork": True, "private": True, "parent": {"full_name": "team/code"}}
                    case "":
                        return {"default_branch": "main", "private": True}
                    case "/git/ref/heads/main":
                        return {"object": {"sha": "base"}}
                    case "/git/commits/base":
                        return {"tree": {"sha": "tree"}}
                    case "/pulls":
                        return {"html_url": "https://github.com/team/code/pull/42"}
                    case _:
                        return {"sha": "new"}

        writes = []
        publisher = FakePublisher("upstream", "fork")
        repo = {"github": "team/code", "fork": "bot/code", "branch": "main"}

        def deny():
            raise WorkerError("delegation revoked")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before, after = root / "before", root / "after"
            before.mkdir()
            after.mkdir()
            (after / ".github").mkdir()
            (after / ".github" / "blocked").write_text("no")
            with self.assertRaises(WorkerError):
                changes_between(before, after)
            (after / ".github" / "blocked").unlink()
            (after / "README.md").write_text("An update.\n")
            changes = changes_between(before, after)
            with self.assertRaisesRegex(WorkerError, "delegation revoked"):
                publisher.publish(repo, "base", changes, lambda: False, deny)
            self.assertEqual(writes, [])
            self.assertEqual(publisher.publish(repo, "base", changes, lambda: False, lambda: None),
                             "https://github.com/team/code/pull/42")
        self.assertEqual([(repo, path, token) for repo, path, token, _ in writes],
                         [("bot/code", route, "fork") for route in
                          ("/git/blobs", "/git/trees", "/git/commits", "/git/refs")] +
                         [("team/code", "/pulls", "upstream")])
        self.assertTrue(writes[-1][3]["draft"])
        self.assertTrue(writes[-2][3]["ref"].startswith("refs/heads/cupel-linear/"))


class DeliveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_unhealthy_ack_and_reply_do_not_block_other_sessions(self):
        workspace, app, bad_ack, bad_reply, good, user = (uid() for _ in range(6))
        attempts = []

        class Sink(ActivitySink):
            def activity(self, session, key, kind, body):
                attempts.append((session, key, kind, body, time.monotonic()))
                if session == bad_ack or session == bad_reply and kind != "thought":
                    raise WorkerError("fixture rejection")
                super().activity(session, key, kind, body)

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "bridge.db")
            sink = Sink(workspace)
            store.save("INSERT INTO installation VALUES(1,?,?,?)", workspace, app, "{}")
            bridge = Bridge(store, sink, None, set())
            client = sink.config["client_id"]
            with http_server(handler(store, sink, b"fixture-only")) as http:
                for session in (bad_ack, bad_reply, good):
                    received = time.monotonic()
                    self.assertEqual(await asyncio.to_thread(status, http, client, workspace, app, session, user,
                                                             "created", body="prompt"), 200)
                    self.assertLess(time.monotonic() - received, 5)
                    store.admit(session, "prompted", user, "next", uid())
                store.save("UPDATE event SET state='reply',kind='response',body=text")
                tasks = [asyncio.create_task(task()) for task in (bridge.ack, bridge.replies)]
                try:
                    await until(lambda: sum(session == good for session, *_ in sink.activities) == 3)
                    self.assertEqual([(kind, body) for session, _, kind, body in sink.activities if session == good][1:],
                                     [("response", "prompt"), ("response", "next")])
                    self.assertEqual([kind for session, _, kind, _ in sink.activities if session == good],
                                     ["thought", "response", "response"])
                    ack_time = next(when for session, _, kind, _, when in attempts if session == good and kind == "thought")
                    self.assertLess(ack_time - received, 10)
                    await until(lambda: sum(session == bad_reply and kind == "response"
                                             for session, _, kind, _, _ in attempts) >= 2)
                    failed = [(key, body) for session, key, kind, body, _ in attempts
                              if session == bad_reply and kind == "response"]
                    self.assertEqual(set(failed), {failed[0]})
                    self.assertEqual(failed[0][1], "prompt")
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)


@dataclass(frozen=True)
class FactoryIssue:
    project: str
    assignee: str
    state: str
    worker: str | None = None
    blocked_by: tuple[str, ...] = ()


class FactoryTest(unittest.IsolatedAsyncioTestCase):
    def test_worker_count_requires_an_integer_in_range(self):
        for workers in (0, 11, True, 2.0, "2", None):
            with self.subTest(workers=workers), self.assertRaisesRegex(ValueError, "workers"):
                Bridge(None, None, None, set(), workers=workers)

    async def test_two_worker_factory_serial_baseline(self):
        # Issues describe the scenario, not a scheduler. Only A and B are delegated
        # to the shared Cupel app in this replay. See factory-scenario.md for the target.
        workspace, cupel, human = (uid() for _ in range(3))
        goal = "Ship C."
        issues = {
            "A": FactoryIssue("factory", human, "ready", "worker-a"),
            "B": FactoryIssue("factory", human, "ready", "worker-b"),
            "C": FactoryIssue("factory", human, "blocked", blocked_by=("A", "B")),
            "X": FactoryIssue("unrelated", human, "ready"),
        }
        sessions = {issue: uid() for issue in issues}
        by_session = {session: issue for issue, session in sessions.items()}
        a_key, b_key = (f"created-{sessions[issue]}" for issue in ("A", "B"))
        help_key, stop_key = uid(), uid()
        help_prompt = "Worker A asks for help checking the handoff. Can Worker B advise?"
        blocked = issues["C"]
        context = f"{goal} C is {blocked.state} by {' and '.join(blocked.blocked_by)}."
        prompts = {issue: f"{item.project}: {context} {issue} is {item.state}; "
                          f"assigned to {item.assignee}, requested worker {item.worker}."
                   for issue, item in issues.items() if item.worker}
        a_started, release_a = asyncio.Event(), asyncio.Event()
        calls, stop_seen, a_state_at_b_start = [], [], []
        loop = asyncio.get_running_loop()
        messages = asyncio.Queue()

        class Sink(ActivitySink):
            def activity(self, session, key, kind, body):
                super().activity(session, key, kind, body)
                loop.call_soon_threadsafe(messages.put_nowait, (session, kind, body))

        class GatedWorker:
            repos = {"test/factory": {}}

            def revision(self, repo):
                return "fixture-revision"

            async def run(self, row, name, revision, acp, remember, cancelled, *, authorize_publish):
                issue = by_session[row["session"]]
                calls.append((issues[issue].worker, row["key"], row["actor"], row["text"]))
                if issue == "A":
                    a_started.set()
                    await release_a.wait()
                    stop_seen.append(cancelled())
                    if stop_seen[-1]:
                        raise Stopped
                    return "Fixture A completed.", None
                if row["action"] == "created":
                    a_state_at_b_start.append(store.one("SELECT state FROM event WHERE key=?", a_key)["state"])
                    return "Fixture B completed.", None
                return "Fixture B help reply.", None

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "bridge.db")
            sink = Sink(workspace)
            store.save("INSERT INTO installation VALUES(1,?,?,?)", workspace, cupel, "{}")
            bridge = Bridge(store, sink, GatedWorker(), set())

            async def replay(issue, action, **kwargs):
                for _ in range(2):
                    self.assertEqual(await asyncio.to_thread(status, http, sink.config["client_id"],
                        workspace, cupel, sessions[issue], human, action, **kwargs), 200)

            with http_server(handler(store, sink, b"fixture-only")) as http:
                # Both events are eligible before the single work loop starts.
                await replay("A", "created", body=prompts["A"])
                await replay("B", "created", body=prompts["B"])
                tasks = [asyncio.create_task(task()) for task in (bridge.ack, bridge.replies, bridge.work)]
                try:
                    async with asyncio.timeout(10):
                        await a_started.wait()
                        self.assertCountEqual([await messages.get() for _ in range(2)],
                                              [(sessions[issue], "thought", ACK) for issue in ("A", "B")])
                        await replay("B", "prompted", body=help_prompt, activity_id=help_key)
                        await replay("A", "prompted", stop=True, activity_id=stop_key)

                        # The HTTP receipts and acks give independent progress while A is held.
                        # A timeout only bounds a broken test; it is not evidence that B stalled.
                        with store.db() as db:
                            self.assertEqual(dict(db.execute("SELECT key,state FROM event")),
                                {a_key: "running", b_key: "queued", help_key: "queued", stop_key: "queued"})
                            self.assertEqual({row["id"] for row in db.execute("SELECT id FROM session")},
                                             {sessions["A"], sessions["B"]})
                        self.assertEqual(calls, [("worker-a", a_key, None, prompts["A"])])

                        release_a.set()
                        self.assertCountEqual([await messages.get() for _ in range(3)], [
                            (sessions["A"], "response", "Stopped. No further work will run for the cancelled requests."),
                            (sessions["B"], "response", "Fixture B completed."),
                            (sessions["B"], "response", "Fixture B help reply."),
                        ])
                        self.assertEqual(stop_seen, [True])
                        self.assertEqual(a_state_at_b_start, ["done"])
                        self.assertEqual(calls, [("worker-a", a_key, None, prompts["A"]),
                                                 ("worker-b", b_key, None, prompts["B"]),
                                                 ("worker-b", help_key, human, help_prompt)])
                        keys = [key for _, key, _, _ in sink.activities]
                        self.assertEqual(len(keys), 5)
                        self.assertEqual(len(set(keys)), 5)
                        self.assertEqual(sink.links, [])
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)

    async def test_parallel_cap_session_order_and_stop_isolation(self):
        started = {key: asyncio.Event() for key in ("a", "b", "b-next", "d")}
        release = {key: asyncio.Event() for key in ("a", "b", "d")}
        resumed = {}

        class GatedWorker:
            repos = {"test/factory": {}}

            def revision(self, repo):
                return "fixture-revision"

            async def run(self, row, name, revision, acp, remember, cancelled, *, authorize_publish):
                key = row["key"]
                resumed[key] = acp
                started[key].set()
                if key in release:
                    await release[key].wait()
                if cancelled():
                    raise Stopped
                remember(f"acp-{key}")
                return row["text"], None

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "bridge.db")
            human, a, b, d = (uid() for _ in range(4))
            for key, session in (("a", a), ("b", b), ("b-next", b), ("d", d)):
                store.admit(session, "prompted", human, key, key)
            bridge = Bridge(store, ActivitySink(uid()), GatedWorker(), set(), workers=2)

            def state(key):
                return store.one("SELECT state FROM event WHERE key=?", key)["state"]

            task = asyncio.create_task(bridge.work())
            try:
                async with asyncio.timeout(5):
                    await started["a"].wait()
                    await started["b"].wait()
                    self.assertEqual(state("d"), "queued")  # The two slots are occupied.
                    store.admit(a, "stop", human, "", "stop-a")
                    release["a"].set()

                    # D takes the free slot, even though B's follow-up was queued first.
                    await started["d"].wait()
                    self.assertEqual(state("a"), "done")
                    self.assertEqual((state("b"), state("b-next")), ("running", "queued"))
                    release["b"].set()
                    await started["b-next"].wait()
                    self.assertEqual(resumed, {"a": None, "b": None, "b-next": "acp-b", "d": None})
                    release["d"].set()
                    await until(lambda: all(state(key) == "reply" for key in ("b", "b-next", "d", "stop-a")))
                    with store.db() as db:
                        self.assertEqual([tuple(row) for row in db.execute("SELECT key,kind,body FROM event ORDER BY seq")], [
                            ("a", None, None), ("b", "response", "b"), ("b-next", "response", "b-next"),
                            ("d", "response", "d"),
                            ("stop-a", "response", "Stopped. No further work will run for the cancelled requests."),
                        ])
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


class Inference(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(data)
        user = [msg["content"] for msg in data["messages"] if msg["role"] == "user"]
        tool = [msg["content"] for msg in data["messages"] if msg["role"] == "tool"]
        if user[-1] == "Wait for stop":
            self.server.waiting.set()
            self.server.release.wait(10)
            return
        if user[-1] == "Update the color" and not tool:
            patch = "*** Begin Patch\n*** Update File: README.md\n@@\n-color: blue\n+color: green\n*** End Patch"
            delta = {"tool_calls": [{"index": 0, "id": "edit", "type": "function",
                "function": {"name": "apply_patch", "arguments": json.dumps({"input": patch})}}]}
            finish = "tool_calls"
        elif user[-1] == "Update the color":
            if self.server.revoke_edit:
                self.server.edit_ready.set()
                self.server.edit_release.wait(10)
            delta, finish = {"content": "Updated the color."}, "stop"
        elif len(user) > 1:
            delta, finish = {"content": "The first answer was blue."}, "stop"
        elif len(tool) < 2:
            path = "@" + str(self.server.private) if not tool else "README.md"
            delta = {"tool_calls": [{"index": 0, "id": f"fixture_{len(tool)}", "type": "function",
                "function": {"name": "read", "arguments": json.dumps({"path": path})}}]}
            finish = "tool_calls"
        else:
            delta, finish = {"content": "The repository answer is blue."}, "stop"
        chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}]
        reply = ("".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


@unittest.skipUnless(os.environ.get("CUPEL_LINEAR_TEST_ACP"), "set CUPEL_LINEAR_TEST_ACP to the built binary")
class PilotTest(unittest.IsolatedAsyncioTestCase):
    async def test_signed_webhooks_resume_real_acp_and_cancel_without_leaking_tools(self):
        class CapturePublisher:
            def publish(self, repo, revision, changes, cancelled, authorize):
                authorize()
                published.append(changes)
                return "https://github.com/test/source/pull/42"

        class LocalWorker:
            @asynccontextmanager
            async def connect(self, checkout, state, edit):
                home = state.parent / (state.name + "-home")
                home.mkdir(exist_ok=True)
                (home / "models.json").write_text(json.dumps([model]))
                if not (home / "sessions").exists():
                    (home / "sessions").symlink_to(state, target_is_directory=True)
                process = await asyncio.create_subprocess_exec(binary, "--model", "fixture", "--worker", "edit" if edit else "read",
                    cwd=checkout, env={"HOME": str(home), "CUPEL_HOME": str(home), "PATH": os.defpath},
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                acp = ACP(process)
                request = acp.request

                async def local_cwd(method, params, **kwargs):
                    if "cwd" in params:
                        stable = checkout if edit else root / "stable-repo"
                        if not edit:
                            stable.mkdir(exist_ok=True)
                            (stable / "README.md").write_bytes((checkout / "README.md").read_bytes())
                        params = params | {"cwd": str(stable)}
                    return await request(method, params, **kwargs)

                acp.request = local_cwd
                try:
                    yield acp
                finally:
                    process.stdin.close()
                    await asyncio.wait_for(process.wait(), 4)

        binary = str(Path(os.environ["CUPEL_LINEAR_TEST_ACP"]).resolve(strict=True))
        with tempfile.TemporaryDirectory() as tmp, http_server(Inference) as inference:
            root = Path(tmp).resolve()
            inference.requests = []
            inference.waiting, inference.release = threading.Event(), threading.Event()
            inference.edit_ready, inference.edit_release = threading.Event(), threading.Event()
            inference.revoke_edit = False
            inference.private = root / "private.txt"
            inference.private.write_text("unrelated-secret")
            model = {"id": "fixture", "name": "Fixture", "api": "openai-completions", "provider": "fixture",
                "baseUrl": f"http://127.0.0.1:{inference.server_port}/v1", "reasoning": False, "input": ["text"],
                "cost": {"input": 0, "output": 0, "cachedRead": 0, "cachedWrite": 0}, "contextWindow": 32768,
                "maxTokens": 1024, "compat": {"requiresApiKey": False}}
            repo = root / "source"
            repo.mkdir()
            (repo / "README.md").write_text("color: blue")
            for arguments in (["init", "-b", "main"], ["add", "README.md"], ["commit", "-m", "Fixture"]):
                subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *arguments], check=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            store = Store(root / "bridge.db")
            workspace, app, session, user = (uid() for _ in range(4))
            linear = ActivitySink(workspace)
            store.save("INSERT INTO installation VALUES(1,?,?,?)", workspace, app, "{}")
            published = []
            runner = Runner(root, LocalWorker(), {"test/source": {"mirror": repo / ".git", "branch": "main",
                            "fork": "bot/source"}, "test/other": {"mirror": repo / ".git", "branch": "main"}},
                            CapturePublisher())
            bridge = Bridge(store, linear, runner, set())
            secret = b"fixture-only"

            def deliver(http, action, *, body="", stop=False, valid=True, activity_id=None, organization=None, age=0):
                return status(http, linear.config["client_id"], workspace, app, session, user, action, body=body,
                              stop=stop, valid=valid, activity_id=activity_id, organization=organization, age=age)

            with http_server(handler(store, linear, secret)) as http:
                tasks = [asyncio.create_task(task()) for task in (bridge.ack, bridge.replies, bridge.work)]
                try:
                    for params, expected in [({"valid": False}, 401), ({"age": 70000}, 401), ({"organization": uid()}, 403)]:
                        self.assertEqual(await asyncio.to_thread(deliver, http, "created", **params), expected)
                    self.assertIsNone(store.one("SELECT 1 FROM event"))
                    for _ in range(2):
                        self.assertEqual(await asyncio.to_thread(deliver, http, "created", body="What color?"), 200)
                    await until(lambda: len(linear.activities) >= 2)
                    self.assertEqual(linear.activities[-1][2], "elicitation")
                    self.assertEqual(inference.requests, [])
                    selection = uid()
                    for _ in range(2):
                        self.assertEqual(await asyncio.to_thread(deliver, http, "prompted", body="/repo test/source", activity_id=selection), 200)
                    await until(lambda: len(linear.activities) >= 3)
                    self.assertEqual(linear.activities[-1][2:], ("response", "The repository answer is blue."))
                    self.assertIn("What color?", str(inference.requests[0]))
                    self.assertEqual({tool["function"]["name"] for tool in inference.requests[0]["tools"]}, {"read", "grep"})
                    self.assertIn("path outside worker checkout", str(inference.requests[1]))
                    self.assertNotIn("unrelated-secret", str(inference.requests))
                    self.assertIn("color: blue", str(inference.requests[2]))
                    saved_session = store.one("SELECT acp FROM session WHERE id=?", session)["acp"]
                    self.assertTrue(saved_session)
                    await until(lambda: store.one("SELECT state FROM event WHERE key=?", selection)["state"] == "done")
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    bridge = Bridge(Store(root / "bridge.db"), linear, runner, set())
                    tasks = [asyncio.create_task(task()) for task in (bridge.ack, bridge.replies, bridge.work)]
                    typed = uid()
                    for _ in range(2):
                        self.assertEqual(await asyncio.to_thread(deliver, http, "prompted", body="Repeat the answer", activity_id=typed), 200)
                    await until(lambda: len(linear.activities) >= 4)
                    self.assertIn("The repository answer is blue.", str(inference.requests[3]))
                    self.assertEqual(store.one("SELECT acp FROM session WHERE id=?", session)["acp"], saved_session)
                    self.assertEqual(await asyncio.to_thread(deliver, http, "prompted", body="Wait for stop"), 200)
                    await until(inference.waiting.is_set)
                    self.assertEqual(await asyncio.to_thread(deliver, http, "prompted", stop=True), 200)
                    await until(lambda: len(linear.activities) >= 5)
                    self.assertTrue(linear.activities[-1][3].startswith("Stopped."))
                    self.assertEqual(len(inference.requests), 5)
                    self.assertEqual(len({entry[1] for entry in linear.activities}), 5)
                    command = "/implement test/source Update the color"
                    self.assertEqual(await asyncio.to_thread(deliver, http, "prompted", body=command), 200)
                    await until(lambda: len(linear.activities) >= 6)
                    self.assertEqual(linear.activities[-1][2], "error")
                    self.assertEqual(published, [])
                    bridge.delegates.add(user)
                    self.assertEqual(await asyncio.to_thread(deliver, http, "prompted", body=command), 200)
                    await until(lambda: len(linear.activities) >= 7)
                    self.assertEqual(published, [[("README.md", "100644", b"color: green\n")]])
                    self.assertEqual((repo / "README.md").read_text(), "color: blue")
                    self.assertEqual(linear.links, [(session, "https://github.com/test/source/pull/42")])
                    for result in (False, WorkerError("fixture unavailable")):
                        inference.revoke_edit = True
                        inference.edit_ready.clear()
                        inference.edit_release.clear()
                        linear.delegation = True
                        count = len(linear.activities)
                        self.assertEqual(await asyncio.to_thread(deliver, http, "prompted", body=command), 200)
                        await until(inference.edit_ready.is_set)
                        linear.delegation = result
                        inference.edit_release.set()
                        await until(lambda: len(linear.activities) > count)
                        self.assertEqual(linear.activities[-1][2], "error")
                        self.assertIn("No draft PR was published", linear.activities[-1][3])
                        self.assertEqual(len(published), 1)
                        self.assertEqual(len(linear.links), 1)
                finally:
                    inference.release.set()
                    inference.edit_release.set()
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)


class PreflightTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        mirror = root / "mirror.git"
        env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "test@example.invalid",
               "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "test@example.invalid"}

        def git(*args, **kwargs):
            return subprocess.check_output(["git", "--git-dir", str(mirror), *args], env=env, **kwargs).strip()

        git("init", "--bare", "-b", "main", "-q")
        tree = git("mktree", input=b"").decode()
        commit = git("commit-tree", tree, "-m", "Fixture").decode()
        git("update-ref", "refs/heads/main", commit)
        self.store = Store(root / "bridge.sqlite3")
        self.workspace, self.app, self.team, self.project, self.issue, self.owner = (uid() for _ in range(6))
        self.file = root / "bridge.json"
        self.config = {"state": str(root), "workspace": self.workspace, "team": self.team, "project": self.project,
                       "preflight_repository": "test/code", "scratch_issue": self.issue, "pr_enabled": False,
                       "repositories": {"test/code": {"mirror": str(mirror), "branch": "main"}}}
        self.calls = []
        self.output = []
        self.token = "synthetic-access-secret"
        self.refresh = "synthetic-refresh-secret"
        issue = {"id": self.issue, "team": {"id": self.team}, "project": {"id": self.project}}
        self.responses = {
            "PreflightViewer": {"viewer": {"id": self.app, "app": True, "organization": {"id": self.workspace}}},
            "PreflightTeam": {"team": {"id": self.team}},
            "PreflightProject": {"project": {"id": self.project, "teams": {"nodes": [{"id": self.team}],
                                                                          "pageInfo": {"hasNextPage": False}}}},
            "PreflightMilestones": {"project": {"projectMilestones": {"nodes": [{"id": uid()}]}}},
            "PreflightIssues": {"issues": {"nodes": [issue]}},
            "PreflightSampleIssue": {"issue": issue},
            "PreflightBlockers": {"issue": issue | {"relations": {"nodes": []},
                                                    "inverseRelations": {"nodes": [{"type": "blocks"}]}}},
            "PreflightComments": {"issue": issue | {"comments": {"nodes": [{"id": uid()}]}}},
            "PreflightScratch": {"issue": issue | {"assignee": {"id": self.owner, "app": False}}},
        }

    def install(self, workspace=None):
        self.store.save("INSERT INTO installation VALUES(1,?,?,?)", workspace or self.workspace, self.app,
                        json.dumps({"access_token": self.token, "refresh_token": self.refresh, "expires": time.time()+3600}))

    def invoke(self, read_session=None, sample_issue=None):
        self.file.write_text(json.dumps(self.config))
        self.calls.clear()
        self.output.clear()

        def graph(document, variables, token):
            self.assertTrue(token == self.token, "Wrong token selected for the fixture app")
            self.assertTrue(document.startswith("query "), "Preflight attempted a non-query operation")
            operation = document.split("(", 1)[0].split()[1]
            self.calls.append((operation, variables))
            response = self.responses[operation]
            if isinstance(response, Exception):
                raise response
            return response

        def unexpected_prompt(_):
            self.fail("Default preflight should not prompt")

        args = [str(self.file)] + (["--smoke"] if read_session else [])
        if sample_issue:
            args += ["--sample-issue", sample_issue]
        initial = self.store.one("SELECT * FROM installation")
        result = preflight(args, graph=graph, read_session=read_session or unexpected_prompt, output=self.output.append)
        self.assertTrue(self.store.one("SELECT * FROM installation") == initial, "Preflight modified the installation")
        self.assertTrue(all(self.token not in line and self.refresh not in line for line in self.output),
                        "Preflight printed a fixture secret")
        return result

    def assert_status(self, operation, status):
        self.assertTrue(any(line.startswith(f"{operation}: {status} | ") for line in self.output), self.output)

    def test_missing_installation_and_wrong_workspaces_stop_scoped_reads(self):
        for case in ("absent", "wrong local workspace", "wrong viewer workspace", "human viewer"):
            with self.subTest(case=case):
                self.store.save("DELETE FROM installation")
                viewer = self.responses["PreflightViewer"]["viewer"]
                viewer["organization"]["id"] = uid() if case == "wrong viewer workspace" else self.workspace
                viewer["app"] = case != "human viewer"
                if case != "absent":
                    self.install(uid() if case == "wrong local workspace" else self.workspace)
                self.assertEqual(self.invoke(), 1)
                self.assert_status("installation", "missing")
                self.assert_status("project", "unverified")
                self.assertEqual([name for name, _ in self.calls],
                                 ["PreflightViewer"] if case in ("wrong viewer workspace", "human viewer") else [])

    def test_scope_must_include_the_allowlisted_repo_and_project_team(self):
        self.install()
        self.config["preflight_repository"] = "test/outside"
        self.assertEqual(self.invoke(), 1)
        self.assert_status("repository", "missing")
        self.assertEqual(self.calls, [])
        self.config["preflight_repository"] = "test/code"
        self.responses["PreflightProject"]["project"]["teams"]["nodes"] = [{"id": uid()}]
        self.assertEqual(self.invoke(), 1)
        self.assert_status("project", "missing")
        self.assertEqual([name for name, _ in self.calls], ["PreflightViewer", "PreflightTeam", "PreflightProject"])
        self.responses["PreflightProject"]["project"]["teams"]["nodes"] = [{"id": self.team}]
        self.responses["PreflightSampleIssue"]["issue"] |= {"project": {"id": uid()}}
        self.assertEqual(self.invoke(sample_issue=self.issue), 1)
        self.assert_status("issues", "missing")
        self.assertEqual(self.calls[-1], ("PreflightSampleIssue", {"id": self.issue}))

    def test_denial_and_inconclusive_results_do_not_mask_other_read_access(self):
        self.install()
        self.responses["PreflightMilestones"] = urllib.error.HTTPError("fixture", 403, self.token, None, None)
        self.responses["PreflightBlockers"] = LinearGraphError([{"extensions": {"type": "forbidden"},
                                                                "message": self.refresh}])
        self.responses["PreflightComments"] = LinearGraphError([{"extensions": {"code": "GRAPHQL_VALIDATION_FAILED"},
                                                                 "message": self.token}])
        self.assertEqual(self.invoke(), 1)
        self.assertIn(("PreflightIssues", {"team": self.team, "project": self.project}), self.calls)
        for operation, status in (("milestones", "missing"), ("issues", "observed"), ("blockers", "missing"),
                                  ("comments", "unverified"), ("post updates (session activities)", "unverified"),
                                  ("change issue state", "unverified"), ("create issues", "unverified"),
                                  ("start sessions (direct app command)", "unsupported")):
            self.assert_status(operation, status)

    def test_scratch_smoke_checks_fresh_app_activity_and_unchanged_human_assignment(self):
        self.install()
        self.assertEqual(self.invoke(), 0)
        self.assert_status("start sessions (mention or delegation)", "unverified")
        for case in ("ok", "changed assignee", "wrong author", "wrong issue", "old session"):
            with self.subTest(case=case):
                sid = uid()
                scratch = self.responses["PreflightScratch"]["issue"]
                scratch["assignee"]["id"] = self.owner

                def acknowledge():
                    self.store.admit(sid, "created", None, "fixture", f"created-{sid}")
                    self.store.save("UPDATE event SET acknowledged=1 WHERE session=?", sid)

                if case == "old session":
                    acknowledge()

                def trigger(_):
                    if case != "old session":
                        acknowledge()
                    ack = self.store.one("SELECT ack FROM event WHERE session=?", sid)["ack"]
                    self.responses["PreflightSession"] = {"agentSession": {"id": sid, "appUser": {"id": self.app},
                        "issue": {"id": uid() if case == "wrong issue" else self.issue}}}
                    self.responses["PreflightActivity"] = {"agentActivity": {"id": ack, "agentSession": {"id": sid},
                        "user": {"id": self.owner if case == "wrong author" else self.app}}}
                    if case == "changed assignee":
                        scratch["assignee"]["id"] = uid()
                    return sid

                self.assertEqual(self.invoke(trigger), 0 if case == "ok" else 1)
                self.assert_status("start sessions (mention or delegation)",
                                   {"wrong issue": "missing", "old session": "unverified"}.get(case, "observed"))
                self.assert_status("post updates (session activities)",
                                   {"wrong issue": "unverified", "old session": "unverified",
                                    "wrong author": "missing"}.get(case, "observed"))
                self.assert_status("human assignment", {"wrong issue": "unverified", "old session": "unverified",
                                                        "changed assignee": "missing"}.get(case, "observed"))


if __name__ == "__main__":
    unittest.main()
