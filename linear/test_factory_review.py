"""Offline coverage for independent review before publication."""

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from factory import Shift
from factory_claims import Claims
from linear_agent import Bridge, Store
from linear_agent_worker import ACP, Runner, Stopped, WorkerError
from test_factory_final import LossyBoard
from test_factory_publish import FORK, HEAD, UPSTREAM, FixturePublisher


MARKER = "SYNTHETIC_REVIEW_MARKER"
PASS = ("VERDICT: PASS\nEvidence: README.md changes blue to green and becomes executable; "
        f"old.txt is removed and new.bin contains ff 00. {MARKER}")
REJECT = PASS.replace('VERDICT: PASS', 'VERDICT: REJECT') + '\nCategory: tests'


class FixtureWorker:
    def __init__(self):
        self.connections = []
        self.sessions = []
        self.review_answer = PASS
        self.review_stop = "end_turn"
        self.reuse_edit_session = False
        self.on_review = lambda: None

    @asynccontextmanager
    async def connect(self, checkout, state, edit):
        self.connections.append((checkout, state, edit))
        stdout = asyncio.StreamReader()
        identifier = '1' if not edit and self.reuse_edit_session else str(len(self.connections))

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
                    self.builder_prompt = params['prompt'][0]['text']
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


def fixture_checks(root, expected):
    fake = root / 'fixture-docker'
    fake.write_text(f'#!{sys.executable}\n' + '''
from pathlib import Path
import sys

args = sys.argv[1:]
if args[0] == 'rm':
    sys.exit(0)
assert args[0] == 'run' and {'--network=none', '--read-only', '--pull=never'} <= set(args)
mount = args[args.index('--mount') + 1]
assert mount.endswith(',dst=/repo,readonly')
checkout = Path(mount.removeprefix('type=bind,src=').split(',')[0])
with Path(__file__).with_name('checks.log').open('a') as log:
    log.write(args[-1] + '\\n')
''' + f'''
for path, mode, content in {expected!r}:
    file = checkout / path
    if content is None:
        assert not file.exists()
    else:
        assert file.read_bytes() == content and file.stat().st_mode & 0o777 == int(mode, 8) & 0o777
sys.exit({{'fail': 1, 'unavailable': 125}}.get(args[-1], 0))
''')
    fake.chmod(0o700)
    return fake, dict(image='sha256:' + 'a' * 64, commands=[['fixture-check', 'pass']], timeout=3)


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
        fake, settings = fixture_checks(self.root, [('README.md', '100755', b'green\n'),
                                                   ('new.bin', '100644', b'\xff\0'), ('old.txt', '100644', None)])
        self.enterContext(patch('factory_verify.DOCKER', str(fake)))
        self.repos = {UPSTREAM: {"mirror": source / ".git", "branch": "main",
                                "github": UPSTREAM, "fork": FORK, "verify": settings}}
        self.worker = FixtureWorker()
        self.runner = Runner(self.root, self.worker, self.repos, review=True)
        self.revision = self.runner.revision(self.repos[UPSTREAM])
        self.publisher = self.runner.publisher = FixturePublisher(self.revision)
        self.publisher.original = [dict(path=p, mode='100644', type='blob', sha='5' * 40)
                                   for p in ('README.md', 'old.txt')]
        self.store = Store(self.root / 'state.db')
        self.workspace, self.issue = str(uuid4()), str(uuid4())

    async def run_implement(self, authorize, cancelled=lambda: False):
        event = {"key": str(uuid4()), "text": "Update the color"}
        return await self.runner.implement(event, UPSTREAM, self.revision, cancelled, store=self.store,
                                           workspace=self.workspace, issue=self.issue, authorize=authorize)

    async def test_propose_reviews_exact_entries_without_publishing(self):
        entries, review = await self.runner.propose({"text": "Update the color"}, UPSTREAM, self.revision, lambda: False)
        self.assertEqual(entries, [("README.md", "100755", b"green\n"),
                                   ("new.bin", "100644", b"\xff\0"), ("old.txt", "100644", None)])
        self.assertEqual(self.worker.manifest, [
            {"path": path, "mode": mode, "deleted": data is None} for path, mode, data in entries])
        self.assertEqual((self.worker.before, self.worker.after, self.worker.binary),
                         (b"blue\n", b"green\n", b"\xff\0"))
        self.assertIn(self.revision, self.worker.prompt)
        self.assertIn('You are the code reviewer, not the builder.', self.worker.prompt)
        self.assertIn('You are the builder.', self.worker.builder_prompt)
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
            self.assertEqual((self.root / 'checks.log').read_text(), 'pass\n')
            checked.append([route for _, route, _ in self.publisher.writes])
            return True

        self.worker.on_review = reviewed
        self.runner.review = False
        answer, url = await self.run_implement(authorize)
        self.assertEqual(checked[0], [])
        self.assertEqual(checked[1][-1], '/git/commits')
        self.assertEqual(checked[2][-1], '/git/refs')
        self.assertIn(url, answer)
        _, route, draft = self.publisher.writes[-1]
        self.assertEqual(route, "/pulls")
        self.assertTrue(draft["draft"])
        for handoff in (answer, repr(draft)):
            for private in (MARKER, "README.md", "old.txt", "new.bin"):
                self.assertNotIn(private, handoff)
        for metadata in (self.revision, HEAD, "Verification: review and required checks passed.", "Isolated checks passed: 1"):
            self.assertIn(metadata, answer)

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

        with self.assertRaisesRegex(WorkerError, "authorization"):
            await self.run_implement(revoked)
        self.assertEqual(self.publisher.writes, [])

    async def test_missing_verification_policy_never_publishes(self):
        settings = self.repos[UPSTREAM]['verify']
        for invalid in (None, dict(settings, commands=[])):
            with self.subTest(settings=invalid):
                self.repos[UPSTREAM]['verify'] = invalid
                with self.assertRaisesRegex(WorkerError, 'Configure isolated checks'):
                    await self.run_implement(lambda: True)
        self.assertEqual(self.worker.connections, [])
        self.assertEqual(self.publisher.writes, [])

    async def test_reviewer_cannot_reuse_the_edit_session(self):
        self.worker.reuse_edit_session = True
        with self.assertRaisesRegex(WorkerError, 'reused the implementation session'):
            await self.run_implement(lambda: True)
        self.assertEqual(self.publisher.writes, [])

    async def test_failed_or_unavailable_checks_leave_later_checks_skipped_and_no_draft(self):
        for action, status in (('fail', 1), ('unavailable', 125)):
            with self.subTest(action=action):
                log = self.root / 'checks.log'
                log.unlink(missing_ok=True)
                self.repos[UPSTREAM]['verify']['commands'] = [['fixture-check', action], ['fixture-check', 'later']]
                with self.assertRaisesRegex(WorkerError, f'exit {status}'):
                    await self.run_implement(lambda: self.fail('Authorized without checks'))
                self.assertEqual(log.read_text().splitlines(), [action])
                self.assertEqual(self.publisher.writes, [])

    async def test_changed_check_policy_cannot_publish_stale_evidence(self):
        def change_policy():
            self.repos[UPSTREAM]['verify']['commands'] = [['fixture-check', 'later']]

        self.worker.on_review = change_policy
        with self.assertRaisesRegex(WorkerError, 'authorization could not be confirmed'):
            await self.run_implement(lambda: self.fail('Authorized with stale checks'))
        self.assertEqual((self.root / 'checks.log').read_text(), 'pass\n')
        self.assertEqual(self.publisher.writes, [])

    async def test_upstream_move_during_final_fork_ref_lookup_prevents_draft(self):
        api = self.publisher.api

        def advance_upstream(repo, path, token, body=None):
            response = api(repo, path, token, body)
            if repo == FORK and path.startswith('/git/ref/heads/') and body is None:
                self.publisher.base = '0' * 40
            return response

        with patch.object(self.publisher, 'api', side_effect=advance_upstream):
            with self.assertRaises(WorkerError) as rejected:
                await self.run_implement(lambda: True)
        self.assertEqual(self.publisher.base, '0' * 40)
        self.assertIsNotNone(self.publisher.ref)
        self.assertNotIn('/pulls', [path for _, path, _ in self.publisher.writes])
        self.assertIn('no longer matches the artifact base', str(rejected.exception))

    async def test_factory_rejection_delivers_one_fixed_comment_and_reuses_private_evidence(self):
        board = LossyBoard()
        board.project = self.workspace
        goal, issue = board.add('Goal'), board.add('Task')
        settings = self.repos[UPSTREAM]['verify']
        options = dict(goal=goal, repository=UPSTREAM, tasks={issue: ['.']}, mode='patch', verify=settings)
        self.worker.review_answer = REJECT
        claims = Claims(self.store, self.workspace)
        shift = Shift(board, claims, self.runner, self.root, options)
        shift.closing = False
        with shift.leadership():
            card = board.read()[issue]
            run = claims.acquire(issue, 'worker-1', 60)
            board.transition(issue, 'Todo', 'In Progress')
            result, artifact = await shift.work(card, board.read(), run, self.revision, 'worker-1')
            self.assertIsNone(artifact)
            board.fail = ('comment', issue)
            shift.finish(card, run, self.revision, result, artifact)
            self.assertEqual(shift.finals.pending(), {issue})
        claims = Claims(Store(self.store.path), self.workspace)
        shift = Shift(board, claims, self.runner, self.root, options)
        shift.finals.flush()
        shift.finals.flush()
        notice = f'Add or update checks that cover the required behavior. See private review for run {run}.'
        self.assertEqual([msg for msg in board.cards[issue]['comments'] if 'REVIEW CHANGES REQUESTED' in msg],
                         ['BLOCKED: REVIEW CHANGES REQUESTED: ' + notice])
        self.assertNotIn('REVIEW CHANGES REQUESTED', str(board.cards[goal]['comments']))
        self.assertNotIn(MARKER, str(board.messages))
        self.assertEqual(shift.latest(issue)['outcome'], 'review_rejected')
        self.assertEqual(board.cards[issue]['state'], 'Backlog')
        self.assertEqual(json.loads((self.root / f'{run}.txt').read_text())['reason'], REJECT)
        self.assertEqual(self.publisher.writes, [])
        self.assertEqual(shift._review_retry(card, '0' * 40), '')
        board.transition(issue, 'Backlog', 'Todo')
        with shift.leadership():
            card = board.read()[issue]
            retry = claims.acquire(issue, 'worker-1', 60)
            board.transition(issue, 'Todo', 'In Progress')
            await shift.work(card, board.read(), retry, self.revision, 'worker-1')
        self.assertIn(MARKER, self.worker.builder_prompt)
        self.assertNotIn(MARKER, self.worker.prompt)
        self.assertNotIn(MARKER, str(board.messages))

    async def test_implement_uses_durable_safe_activity_and_private_retry(self):
        self.worker.review_answer = REJECT.replace('Category: tests', 'Category: ' + MARKER)
        session, actor, first = (str(uuid4()) for _ in range(3))
        activities = {}
        linear = SimpleNamespace(config={'workspace': self.workspace}, delegated_issue=lambda sid: self.issue,
                                 delegated=lambda sid, issue: (sid, issue) == (session, self.issue),
                                 activity=lambda sid, key, kind, body: activities.setdefault(key, (sid, kind, body)))
        bridge = Bridge(self.store, linear, self.runner, {actor})
        for key in (first, str(uuid4())):
            for _ in range(2):
                self.store.admit(session, 'prompted', actor, f'/implement {UPSTREAM} Update the color', key)
            row = self.store.one('SELECT * FROM event WHERE key=?', key)
            await bridge.work_one(row)
            row = self.store.one('SELECT * FROM event WHERE key=?', key)
            self.assertEqual(row['kind'], 'error')
            self.assertIn(f'See private review for run {key}.', row['body'])
            self.assertIn('Inspect the private review', row['body'])
            self.assertNotIn(MARKER, row['body'])
            self.assertNotIn('README.md', row['body'])
            await bridge.deliver_one(row, False)
        self.assertEqual(len(activities), 2)
        self.assertIn(MARKER, (self.root / f'{first}.review').read_text())
        self.assertIn(MARKER, self.worker.builder_prompt)
        self.assertNotIn(MARKER, self.worker.prompt)
        self.assertEqual(self.publisher.writes, [])
