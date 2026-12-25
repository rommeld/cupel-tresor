from datetime import datetime
import json
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from floor_crew import read_crew


def block(number, label):
    return dict(block_id=f'block:00000000-0000-0000-0000-{number:012d}', label=label, owner='fixture metadata')


def record(state, stamp='2025-01-01T10:00:00Z', app='cupel', *, key='fixture-turn', pid=123):
    return dict(id=key, app=app, effective_app=app, state=state, updated_at=stamp,
                owner={'pid': pid}, msg='fixture metadata')


class CrewTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('floor_crew.environ', {}))
        now = datetime.fromisoformat('2025-01-01T10:02:00Z').timestamp()
        self.enterContext(patch('floor_crew.wall_time', return_value=now))
        self.calls = []

    def read(self, rows, replies):
        def rex(argv, *, stdin, stderr, timeout):
            self.assertEqual(argv[:5], ['rex', '--autostart=false', '--timeout', '400ms', 'block'])
            self.assertEqual((stdin, stderr), (subprocess.DEVNULL, subprocess.DEVNULL))
            self.assertTrue(0 < timeout <= .5)
            args = argv[5:]
            self.calls.append(args)
            if args == ['ls', '--short=false', '--json']:
                result = rows if isinstance(rows, Exception) else {'blocks': rows}
            else:
                self.assertEqual(args, ['call', '-b', args[2], 'program_status'])
                result = replies[args[2]]
            if isinstance(result, Exception):
                raise result
            return json.dumps(result).encode()

        with patch('floor_crew.subprocess.check_output', side_effect=rex):
            return read_crew()

    def test_reads_only_labelled_blocks_and_normalizes_latest_cupel_status(self):
        rows = [block(i, label) for i, label in enumerate(('tray-kit', 'Lin', 'Jo', 'Ada-desk', 'Ivy', 'Max', 'Linens'))]
        latest = [record('done', '2025-01-01T10:01:00+00:00'), record('working'),
                  record('working', '2025-01-01T11:00:00Z', 'not-cupel')]
        replies = dict(zip((row['block_id'] for row in rows), (
            {'records': latest}, {'records': [record('working')]}, {'records': []}, {'records': [record('blocked')]},
            {'records': [record('idle')]}, subprocess.TimeoutExpired('fixture', .5),
        )))
        self.assertEqual(self.read(rows, replies), (('Ada', 'waiting'), ('Lin', 'working'), ('Ivy', 'idle'),
                                                    ('Max', 'offline'), ('Kit', 'idle'), ('Jo', 'unknown')))
        self.assertEqual(len(self.calls), 7)

    def test_completed_record_does_not_hide_concurrent_long_running_work(self):
        lin = block(1, 'Lin')
        records = [record('done', '2025-01-01T10:01:00Z', key='other-turn'),
                   record('working', '2025-01-01T08:30:00Z')]
        self.assertEqual(self.read([lin], {lin['block_id']: {'records': records}}), (('Lin', 'working'),))

    def test_stale_or_unconfirmed_active_record_never_reports_work(self):
        lin = block(1, 'Lin')
        for case, records in (
            ('stale', [record('working', '2024-12-31T23:00:00Z'), record('done', key='other-turn')]),
            ('owner unavailable', [record('working', '2025-01-01T10:01:00Z', pid=None), record('working')]),
            ('invalid identity', [record('working', key=None)]),
            ('future update', [record('working', '2025-01-01T10:03:00Z')]),
        ):
            with self.subTest(case=case):
                self.assertEqual(self.read([lin], {lin['block_id']: {'records': records}}), (('Lin', 'unknown'),))

    def test_ambiguous_names_and_ids_are_not_queried(self):
        rows = [block(1, 'Ada'), block(2, 'Ada-other'), block(3, 'Lin-Kit'), block(4, 'Kit'), block(5, 'Jo'),
                block(5, 'Ivy'), block(6, 'unlabelled')]
        rows[-1]['creator_name'] = 'Max'
        self.assertEqual(self.read(rows, {}), ())
        self.assertEqual(self.calls, [['ls', '--short=false', '--json']])

    def test_missing_rex_and_nonlocal_route_return_no_crew(self):
        self.assertEqual(self.read(FileNotFoundError(), {}), ())
        self.calls.clear()
        with patch('floor_crew.environ', {'REX_SERVER': 'tcp://fixture.invalid:1'}):
            self.assertEqual(self.read([block(1, 'Ada')], {}), ())
        self.assertEqual(self.calls, [])

    def test_expired_budget_and_tied_records_never_report_work(self):
        ada, lin = block(1, 'Ada'), block(2, 'Lin')
        replies = {ada['block_id']: {'records': [record('working'), record('done')]}}
        ticks = iter((0, .1, .2, 1.5))
        with patch('floor_crew.time', SimpleNamespace(monotonic=lambda: next(ticks))):
            self.assertEqual(self.read([ada, lin], replies), (('Ada', 'unknown'), ('Lin', 'unknown')))
        self.assertEqual(len(self.calls), 2)


if __name__ == '__main__':
    unittest.main()
