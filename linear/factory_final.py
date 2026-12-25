from hashlib import sha256
import json
import re
from threading import Lock
from uuid import UUID

from linear_agent_worker import REVIEW_ACTIONS, WorkerError, review_notice


RESULT = {'In Review': 'HANDOFF', 'Backlog': 'BLOCKED'}
CATEGORY = {'completed': 'completed', 'blocked': 'dependency', 'clarification_required': 'clarification',
            'failed': 'execution', 'verification_failed': 'verification'}
FIELDS = ('id', 'identifier', 'title', 'description', 'priority', 'milestone', 'parent', 'assignee', 'delegate')


def fingerprint(card, omit=None):
    fields = [card[k] for k in FIELDS]
    fields.append(sorted(set(card['blockers']) - {omit}))
    return sha256(json.dumps(fields).encode()).hexdigest()


class Conflict(Exception):
    pass


class Finals:
    def __init__(self, board, claims, allowed):
        self.board, self.store, self.project = board, claims.store, claims.project
        self.allowed = set(allowed)
        self.lock = Lock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS factory_final (
                project TEXT NOT NULL, issue TEXT NOT NULL, run TEXT NOT NULL,
                target TEXT NOT NULL, fingerprint TEXT NOT NULL, peer TEXT, summary TEXT,
                status TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY (project, issue, run))''')
            if 'summary' not in {row['name'] for row in db.execute('PRAGMA table_info(factory_final)')}:
                db.execute('ALTER TABLE factory_final ADD COLUMN summary TEXT')
            self._reject_conflicts(db)

    def stage(self, card, run, target, body, peer=None, *, record=None, correction=None):
        """Record the intent; render the handoff from fixed status, never caller text."""
        issue = card['id']
        ids = (issue, run) if peer is None else (issue, run, peer)
        if (issue not in self.allowed or target not in RESULT or
                (peer is not None and (peer == issue or peer not in self.allowed)) or
                any(str(UUID(value)) != value for value in ids)):
            raise WorkerError('Invalid factory finalization intent.')
        digest, summary = fingerprint(card), None
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if record is not None:
                goal, repo, revision, artifact = record
                if body not in CATEGORY or target != ('In Review' if body == 'completed' else 'Backlog'):
                    raise WorkerError('Invalid factory outcome.')
                if correction is not None and (correction not in REVIEW_ACTIONS or body != 'failed' or peer or artifact):
                    raise WorkerError('Invalid review correction.')
                claim = db.execute('SELECT worker FROM factory_claim WHERE project=? AND issue=? AND run=?',
                                   (self.project, issue, run)).fetchone()
                if claim is None:
                    raise WorkerError('Lost claim. Inspect before reconciling.')
                worker = claim['worker']
                if not re.fullmatch(r'worker-[1-9][0-9]{0,3}', worker):
                    worker = 'worker'
                public_revision = revision if re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', revision) else 'unavailable'
                checks = ('failed' if body == 'verification_failed' else
                          'passed' if body == 'completed' and artifact else 'not confirmed')
                summary = (f'{CATEGORY[body]}; {worker}; run {run}; revision {public_revision}; '
                           f'checks {checks}. Details saved locally.')
                if correction is not None:
                    summary = review_notice(correction, run)
                    body = 'review_rejected'
                db.execute('''INSERT INTO factory_result(project, goal, repo, issue, run, revision, fingerprint,
                              outcome, artifact) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(run) DO NOTHING''',
                           (self.project, goal, repo, issue, run, revision, digest, body, artifact))
            db.execute('''INSERT INTO factory_final(project, issue, run, target, fingerprint, peer, summary)
                          VALUES (?,?,?,?,?,?,?) ON CONFLICT(project, issue, run) DO NOTHING''',
                       (self.project, issue, run, target, digest, peer, summary))

    def pending(self):
        return {row['issue'] for row in self._rows(False)}

    def conflicts(self):
        return {row['issue'] for row in self._rows(True)}

    def _rows(self, conflicts):
        with self.store.db() as db:
            return db.execute('''SELECT * FROM factory_final WHERE project=? AND (status='conflict')=?
                                 ORDER BY rowid''', (self.project, conflicts)).fetchall()

    def flush(self):
        with self.lock:
            for row in self._rows(False):
                try:
                    self._deliver(row)
                except Conflict:
                    self._status(row, 'conflict')
                except Exception:
                    continue

    def _key(self, row):
        return self.project, row['issue'], row['run']

    def _status(self, row, status):
        with self.store.db() as db:
            db.execute('UPDATE factory_final SET status=? WHERE project=? AND issue=? AND run=?',
                       (status, *self._key(row)))
            if status == 'conflict':
                self._reject_conflicts(db)

    def _reject_conflicts(self, db):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='factory_result'").fetchone():
            db.execute('''UPDATE factory_result SET outcome='failed', artifact=NULL
                          WHERE (outcome IS NOT 'failed' OR artifact IS NOT NULL)
                          AND (project, issue, run) IN (SELECT project, issue, run FROM factory_final
                                                       WHERE project=? AND status='conflict')''', (self.project,))

    def _claim(self, row):
        if not self.store.one('SELECT 1 FROM factory_claim WHERE project=? AND issue=? AND run=?', *self._key(row)):
            raise Conflict

    def _current(self, row, *, terminal=False, require_peer=False):
        issue, peer = row['issue'], row['peer']
        if (getattr(self.board, 'project', self.project) != self.project or issue not in self.allowed or
                (peer is not None and peer not in self.allowed)):
            raise Conflict
        self._claim(row)
        cards = self.board.read()
        self._claim(row)
        card = cards.get(issue)
        if not card or (peer is not None and peer not in cards):
            raise Conflict
        has_peer = peer is not None and peer in card['blockers']
        if row['fingerprint'] not in (fingerprint(card), fingerprint(card, peer) if has_peer else None):
            raise Conflict
        reached = card['state'] == row['target']
        if (reached and not terminal) or (not reached and card['state'] != 'In Progress'):
            raise Conflict
        if peer is not None and (reached or require_peer) and not has_peer:
            raise Conflict
        if peer is not None and not has_peer:
            seen, todo = set(), [peer]
            while todo:
                blocker = todo.pop()
                if blocker == issue:
                    raise Conflict
                if blocker not in seen:
                    seen.add(blocker)
                    todo.extend(cards.get(blocker, {}).get('blockers', ()))
        return reached, has_peer

    def _deliver(self, row):
        issue, run, target, peer = (row[k] for k in ('issue', 'run', 'target', 'peer'))
        reached, has_peer = self._current(row, terminal=row['status'] == 'transition')
        if not reached:
            key = f'final:{self.project}:{issue}:{run}'
            summary = row['summary']
            if peer is not None:
                if not has_peer:
                    self.board.block(issue, peer)
                    self._current(row, require_peer=True)
                self.board.comment(peer, f'HELP: {summary}' if summary else
                                   f'A factory task needs help. See local run {run}.', key + ':help')
                self._current(row, require_peer=True)
            self.board.comment(issue, f'{RESULT[target]}: {summary}' if summary else
                               f'{RESULT[target]}. Details saved locally for run {run}.', key + ':result')
            self._current(row, require_peer=True)
            self._status(row, 'transition')
            self.board.transition(issue, 'In Progress', target)
            if not self._current(row, terminal=True)[0]:
                return
        with self.store.db() as db:
            args = self._key(row)
            if db.execute('DELETE FROM factory_claim WHERE project=? AND issue=? AND run=?', args).rowcount != 1:
                raise Conflict
            db.execute('DELETE FROM factory_final WHERE project=? AND issue=? AND run=?', args)
