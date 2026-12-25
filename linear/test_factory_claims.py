"""Concurrent ownership and recovery across SQLite connections."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from uuid import UUID

from factory_claims import Claims
from linear_agent import Store


class ClaimsTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "state.db"
        self.claims = Claims(Store(self.path), "project")

    def race(self, operation):
        clients = [Claims(Store(self.path), "project") for _ in range(8)]
        start = Barrier(len(clients), timeout=5)

        def compete(client):
            start.wait()
            return operation(client)

        with ThreadPoolExecutor(max_workers=len(clients)) as pool:
            return list(pool.map(compete, clients))

    def test_only_one_acquirer_wins(self):
        for issue in ("issue", "lead"):
            with self.subTest(issue=issue):
                if issue == "lead":
                    expired = self.claims.acquire(issue, "old worker", 0)
                runs = self.race(lambda client: client.acquire(issue, "worker", 600))
                winners = [run for run in runs if run is not None]
                self.assertEqual(len(winners), 1)
                run, = winners
                self.assertEqual(str(UUID(run)), run)
                if issue == "lead":
                    self.assertNotEqual(run, expired)
                    self.assertFalse(self.claims.release(issue, expired))
                self.assertTrue(self.claims.valid(issue, run))

    def test_expired_worker_survives_restart_until_reconciled(self):
        run = self.claims.acquire("issue", "old worker", 0)
        original, = self.claims.active()
        claims = Claims(Store(self.path), "project")
        row, = claims.active()
        self.assertEqual(row, {"issue": "issue", "worker": "old worker", "run": run,
                               "expires": original["expires"]})
        self.assertFalse(claims.valid("issue", run))
        self.assertFalse(claims.renew("issue", run, 600))
        self.assertFalse(claims.release("issue", run))
        self.assertIsNone(claims.acquire("issue", "new worker", 600))
        self.assertFalse(claims.reconcile("issue", "wrong run"))
        self.assertTrue(claims.reconcile("issue", run))
        replacement = claims.acquire("issue", "new worker", 600)
        self.assertNotEqual(run, replacement)
        self.assertFalse(self.claims.renew("issue", run, 600))
        self.assertFalse(self.claims.release("issue", run))
        self.assertFalse(self.claims.reconcile("issue", run))
        self.assertFalse(claims.reconcile("issue", replacement))
        before, = claims.active()
        self.assertTrue(claims.renew("issue", replacement, 1200))
        self.assertGreater(claims.active()[0]["expires"], before["expires"])
        self.assertTrue(claims.release("issue", replacement))
        self.assertEqual(claims.active(), [])

    def test_budget_race_respects_durable_usage(self):
        self.assertFalse(self.claims.spend(0))
        self.assertEqual(self.claims.spent(), 0)
        self.assertTrue(self.claims.spend(3))
        self.assertEqual(sum(self.race(lambda client: client.spend(3))), 2)
        reopened = Claims(Store(self.path), "project")
        self.assertEqual(reopened.spent(), 3)
        self.assertFalse(reopened.spend(3))
        other = Claims(Store(self.path), "other")
        self.assertEqual(other.spent(), 0)
        self.assertTrue(other.spend(1))


if __name__ == "__main__":
    unittest.main()
