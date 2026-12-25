"""Durable factory leases and turn counts scoped to a Linear project."""

import time
import uuid


class Claims:
    def __init__(self, store, project):
        self.store, self.project = store, project
        with store.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS factory_claim (
                    project TEXT NOT NULL, issue TEXT NOT NULL, worker TEXT NOT NULL,
                    run TEXT NOT NULL UNIQUE, expires REAL NOT NULL,
                    PRIMARY KEY (project, issue)
                );
                CREATE TABLE IF NOT EXISTS factory_budget (
                    project TEXT PRIMARY KEY NOT NULL, spent INTEGER NOT NULL
                );
            """)

    def acquire(self, issue, worker, ttl):
        run = str(uuid.uuid4())
        with self.store.db() as db:
            # Sample the clock after acquiring the write lock, not before waiting for it.
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            changed = db.execute("""
                INSERT INTO factory_claim (project, issue, worker, run, expires)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (project, issue) DO UPDATE SET
                    worker=excluded.worker, run=excluded.run, expires=excluded.expires
                WHERE excluded.issue='lead' AND factory_claim.expires<=?
            """, (self.project, issue, worker, run, now + ttl, now)).rowcount
        return run if changed else None

    def renew(self, issue, run, ttl):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            return db.execute("""
                UPDATE factory_claim SET expires=?
                WHERE project=? AND issue=? AND run=? AND expires>?
            """, (now + ttl, self.project, issue, run, now)).rowcount == 1

    def valid(self, issue, run):
        with self.store.db() as db:
            row = db.execute("""
                SELECT expires FROM factory_claim WHERE project=? AND issue=? AND run=?
            """, (self.project, issue, run)).fetchone()
            return row is not None and row["expires"] > time.time()

    def release(self, issue, run):
        # An expired claim needs reconciliation, not a late worker's release.
        return self._delete(issue, run, expired=False)

    def reconcile(self, issue, run):
        return self._delete(issue, run, expired=True)

    def _delete(self, issue, run, *, expired):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            return db.execute("""
                DELETE FROM factory_claim
                WHERE project=? AND issue=? AND run=? AND (expires<=?)=?
            """, (self.project, issue, run, time.time(), expired)).rowcount == 1

    def active(self):
        with self.store.db() as db:
            return [dict(row) for row in db.execute("""
                SELECT issue, worker, run, expires FROM factory_claim WHERE project=?
            """, (self.project,))]

    def spend(self, limit, turns=1):
        if type(turns) is not int or turns < 1:
            raise ValueError('Expected positive turn count.')
        with self.store.db() as db:
            return db.execute("""
                INSERT INTO factory_budget (project, spent)
                SELECT :project, :turns WHERE :limit >= :turns
                ON CONFLICT (project) DO UPDATE SET spent=factory_budget.spent+:turns
                WHERE factory_budget.spent+:turns <= :limit
            """, {"project": self.project, "limit": limit, "turns": turns}).rowcount == 1

    def spent(self):
        with self.store.db() as db:
            row = db.execute("SELECT spent FROM factory_budget WHERE project=?", (self.project,)).fetchone()
            return row["spent"] if row is not None else 0
