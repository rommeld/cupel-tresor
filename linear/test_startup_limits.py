"""Offline startup observations must not reserve, authorize, or repair anything."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from factory_claims import Claims
from factory_final import Finals
from linear_agent import Store
from startup_limits import inspect_limits


PROJECT = '00000000-0000-0000-0000-000000000212'


class StartupLimitsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / 'local.sqlite3'
        self.store = Store(self.path)
        self.claims = Claims(self.store, PROJECT)
        Finals(None, self.claims, ())
        self.options = dict(turn_limit=3, workers=1, mode='read')

    def files(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_ctime_ns)
                for p in self.root.iterdir()}

    def inspect(self, **kwargs):
        return inspect_limits(self.root, PROJECT, options=self.options, now=100, **kwargs)

    def test_repeat_and_parallel_checks_preserve_records_and_never_approve(self):
        self.assertTrue(self.claims.spend(3))
        # CLI approval is not persisted; comments/config flags cannot replace it.
        self.options.update(trust_local=True, approved=True, estimated_cost=1234567)
        before = self.files()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.inspect(), range(12)))
        for result in results:
            self.assertEqual(result.authorization, 'unknown')
            self.assertIn('No confirmed authorization', result.summary())
            self.assertNotIn('1234567', repr(result) + result.summary())
            self.assertEqual((result.spent, result.reservations, result.slots), (1, 'available', 'available'))
        self.assertEqual(self.files(), before)
        self.assertEqual(self.claims.spent(), 1)

    def test_pause_exhaustion_and_slots_follow_cumulative_records(self):
        with self.store.db() as db:
            db.executemany('INSERT INTO factory_claim VALUES (?,?,?,?,?)', [
                (PROJECT, 'lead', 'lead', 'lead-run', 1000),
                (PROJECT, 'stale', 'worker-1', 'stale-run', 100),
                (PROJECT, 'pending', 'worker-2', 'pending-run', 1000),
            ])
            db.execute('INSERT INTO factory_final(project,issue,run,target,fingerprint) VALUES (?,?,?,?,?)',
                       (PROJECT, 'pending', 'pending-run', 'Backlog', 'fixture'))
        self.assertEqual(self.inspect().slots, 'available')
        with self.store.db() as db:
            db.execute('INSERT INTO factory_claim VALUES (?,?,?,?,?)',
                       (PROJECT, 'active', 'worker-3', 'active-run', 1000))
        self.assertEqual(self.inspect().slots, 'no worker slots')
        self.assertTrue(self.claims.spend(3, 2))
        self.options['mode'] = 'patch'  # A patch reserves two turns, not one.
        self.assertEqual(self.inspect().reservations, 'exhausted')
        self.assertTrue(self.claims.spend(3))
        flag = self.root / f'{PROJECT}.paused'
        flag.touch()
        before = self.files()
        for _ in range(3):
            result = self.inspect()
            self.assertEqual((result.pause, result.reservations, result.slots),
                             ('paused', 'exhausted', 'no worker slots'))
        self.assertEqual(self.files(), before)
        self.assertEqual(Claims(self.store, PROJECT).spent(), 3)

    def test_unknown_sources_and_limits_do_not_grant_capacity(self):
        before = self.files()
        self.assertEqual(inspect_limits().reservations, 'unknown')
        for options in (None, {}, dict(turn_limit='3', workers=True),
                        dict(turn_limit=3, workers=1, mode='invalid')):
            with self.subTest(options=options):
                result = inspect_limits(self.root, PROJECT, options=options)
                self.assertEqual(result.reservations, 'unknown')
                self.assertEqual(result.authorization, 'unknown')
        self.assertEqual(self.files(), before)
        self.path.unlink()
        for contents in (None, b'not sqlite', b''):
            with self.subTest(contents=contents):
                if contents is not None:
                    self.path.write_bytes(contents)
                before = self.files()
                result = self.inspect()
                self.assertEqual((result.records, result.reservations, result.slots),
                                 ('unknown', 'unknown', 'unknown'))
                self.assertEqual(self.files(), before)

    def test_wal_or_unsafe_pause_is_unknown_without_side_effects(self):
        flag = self.root / f'{PROJECT}.paused'
        flag.symlink_to(self.path)
        before = self.files()
        self.assertEqual(self.inspect().pause, 'unknown')
        self.assertEqual(self.files(), before)
        flag.unlink()
        journal = self.path.with_name(self.path.name + '-journal')
        journal.write_bytes(b'fixture')
        before = self.files()
        self.assertEqual(self.inspect().records, 'unknown')
        self.assertEqual(self.files(), before)
        journal.unlink()
        with self.store.db() as db:
            db.execute('INSERT INTO factory_budget VALUES (?,1)', (PROJECT,))
            db.commit()
            before = self.files()
            result = self.inspect()
            self.assertEqual((result.records, result.reservations), ('unknown', 'unknown'))
            self.assertEqual(self.files(), before)
        self.assertEqual(self.inspect().spent, 1)

    def test_malformed_or_missing_budget_is_unavailable_not_zero(self):
        flag = self.root / f'{PROJECT}.paused'
        flag.touch()
        for value in (-1, 'unreadable'):
            with self.subTest(value=value):
                self.store.save('INSERT OR REPLACE INTO factory_budget VALUES (?,?)', PROJECT, value)
                before = self.files()
                result = self.inspect()
                self.assertEqual((result.pause, result.records, result.spent, result.reservations),
                                 ('paused', 'unknown', None, 'unknown'))
                self.assertEqual(self.files(), before)
        self.store.save('DROP TABLE factory_budget')
        before = self.files()
        self.assertEqual(self.inspect().reservations, 'unknown')
        self.assertEqual(self.files(), before)

    def test_bridge_installation_is_not_execution_approval(self):
        self.store.save('INSERT INTO installation VALUES (1,?,?,?)', PROJECT, PROJECT,
                        '{"access_token":"synthetic-private-canary","expires":9999999999}')
        self.path.rename(self.root / 'bridge.sqlite3')
        before = self.files()
        for _ in range(2):
            result = self.inspect(database='bridge.sqlite3')
            self.assertEqual((result.records, result.authorization), ('observed', 'unknown'))
            self.assertNotIn('synthetic-private-canary', repr(result) + result.summary())
        self.assertEqual(self.files(), before)


if __name__ == '__main__':
    unittest.main()
