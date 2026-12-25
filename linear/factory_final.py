from hashlib import sha256
import json
from threading import Lock
from uuid import UUID

from linear_agent_worker import WorkerError


RESULT = {'In Review': 'HANDOFF', 'Backlog': 'BLOCKED'}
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
        self.store.save('''CREATE TABLE IF NOT EXISTS factory_final (
            project TEXT NOT NULL, issue TEXT NOT NULL, run TEXT NOT NULL,
            target TEXT NOT NULL, fingerprint TEXT NOT NULL, peer TEXT,
            status TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY (project, issue, run))''')

    def stage(self, card, run, target, body, peer=None):
        """Record the intent; render the handoff from fixed status, never caller text."""
        issue = card['id']
        ids = (issue, run) if peer is None else (issue, run, peer)
        if (issue not in self.allowed or target not in RESULT or
                (peer is not None and (peer == issue or peer not in self.allowed)) or
                any(str(UUID(value)) != value for value in ids)):
            raise WorkerError('Invalid factory finalization intent.')
        self.store.save('''INSERT INTO factory_final(project, issue, run, target, fingerprint, peer)
                           VALUES (?,?,?,?,?,?) ON CONFLICT(project, issue, run) DO NOTHING''',
                        self.project, issue, run, target, fingerprint(card), peer)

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
        self.store.save('UPDATE factory_final SET status=? WHERE project=? AND issue=? AND run=?',
                        status, *self._key(row))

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
            if peer is not None:
                if not has_peer:
                    self.board.block(issue, peer)
                    self._current(row, require_peer=True)
                self.board.comment(peer, f'A factory task needs help. See local run {run}.', key + ':help')
                self._current(row, require_peer=True)
            self.board.comment(issue, f'{RESULT[target]}. Details saved locally for run {run}.', key + ':result')
            self._current(row, require_peer=True)
            self._status(row, 'transition')
            self.board.transition(issue, 'In Progress', target)
            if not self._current(row, terminal=True)[0]:
                raise Conflict
        with self.store.db() as db:
            args = self._key(row)
            if db.execute('DELETE FROM factory_claim WHERE project=? AND issue=? AND run=?', args).rowcount != 1:
                raise Conflict
            db.execute('DELETE FROM factory_final WHERE project=? AND issue=? AND run=?', args)
