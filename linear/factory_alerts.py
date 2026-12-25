"""Private decision notifications for the factory watcher."""

import json
import os
import stat
from time import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from linear_agent_worker import NoRedirect


MESSAGES = {
    'review': 'Review needed.',
    'blocked': 'Work is blocked.',
    'approval': 'Approval needed.',
    'limit': 'A limit was reached.',
    'recovery': 'Recovery needs attention.',
    'offline': 'Factory is offline.',
}
SCOPE = 'WHERE project=? AND goal=?'
RETRY_MIN, RETRY_MAX = 30, 900


def post(path, body, key):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('Invalid alert webhook file.')
        raw = file.read(4097)
    if len(raw) > 4096:
        raise ValueError('Invalid alert webhook file.')
    url = raw.strip().decode('ascii')
    target = urlsplit(url)
    if (target.scheme != 'https' or not target.hostname or '@' in target.netloc or '#' in url
            or '\\' in url or any(not 33 <= ord(c) <= 126 for c in url)):
        raise ValueError('Invalid alert webhook destination.')
    request = Request(url, json.dumps({'text': body}).encode(), {
        'Content-Type': 'application/json', 'Idempotency-Key': key,
    }, method='POST')
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=4) as response:
            if not 200 <= response.status < 300:
                raise ValueError('Alert webhook did not confirm delivery.')
    except HTTPError as error:
        error.close()
        raise ValueError('Alert webhook did not confirm delivery.') from None


class Alerts:
    def __init__(self, store, project, goal, board, options):
        self.store, self.scope, self.board = store, (project, goal), board
        self.issue, self.url_file = options.get('alert_issue'), options.get('alert_url_file')
        if self.issue is not None:
            try:
                if str(UUID(self.issue)) != self.issue.lower():
                    raise ValueError
                self.issue = self.issue.lower()
            except (TypeError, ValueError, AttributeError):
                raise ValueError('Expected an alert issue UUID.') from None
        store.save('''CREATE TABLE IF NOT EXISTS factory_alert_episode (
            project TEXT NOT NULL, goal TEXT NOT NULL, episode TEXT NOT NULL,
            sent TEXT NOT NULL DEFAULT '', pending TEXT NOT NULL DEFAULT '',
            delay INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (project, goal))''')

    def update(self, reasons):
        supplied = tuple(reasons)
        if not supplied:
            self.store.save('DELETE FROM factory_alert_episode ' + SCOPE, *self.scope)
            return
        active = {r for r in supplied if isinstance(r, str) and r in MESSAGES}
        if not active or not (self.issue or self.url_file):
            return
        now = time()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM factory_alert_episode ' + SCOPE, self.scope).fetchone()
            if row is None:
                db.execute('INSERT INTO factory_alert_episode(project,goal,episode) VALUES(?,?,?)',
                           (*self.scope, str(uuid4())))
                row = db.execute('SELECT * FROM factory_alert_episode ' + SCOPE, self.scope).fetchone()
            sent = set(row['sent'].split())
            unseen = active - sent
            if not unseen or row['retry_at'] > now:
                return
            pending = set(row['pending'].split())
            batch = pending if pending and pending <= unseen else unseen
            codes = ' '.join(sorted(batch))
            delay = min(RETRY_MAX, max(RETRY_MIN, row['delay'] * 2))
            retry_at = now + delay
            db.execute('UPDATE factory_alert_episode SET pending=?, delay=?, retry_at=? ' + SCOPE,
                       (codes, delay, retry_at, *self.scope))
        body = 'Cupel: ' + ' '.join(MESSAGES[reason] for reason in sorted(batch))
        key = str(uuid5(NAMESPACE_URL, 'cupel:factory-alert:' + row['episode'] + ':' + codes))
        try:
            if self.url_file and ('offline' in active or not self.issue):
                post(self.url_file, body, key)
            else:
                self.board.comment(self.issue, body, 'factory-alert:' + key)
        except Exception:
            return
        self.store.save("UPDATE factory_alert_episode SET sent=?, pending='', delay=0, retry_at=0 "
                        + SCOPE + ' AND episode=? AND retry_at=?',
                        ' '.join(sorted(sent | batch)), *self.scope, row['episode'], retry_at)
