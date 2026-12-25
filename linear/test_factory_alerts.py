import json
from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.request import HTTPSHandler, build_opener
from urllib.response import addinfourl
from uuid import UUID

from factory_alerts import Alerts
from linear_agent import Store


ISSUE = str(UUID(int=1))


class WebhookFixture(HTTPSHandler):
    def __init__(self):
        super().__init__()
        self.requests = []
        self.status = 302

    def https_open(self, request):
        self.requests.append(request)
        headers = Message()
        if self.status == 302:
            headers['Location'] = 'https://redirect.invalid/'
        response = addinfourl(BytesIO(), headers, request.full_url, self.status)
        response.msg = 'Fixture response'
        return response


class AlertsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / 'state.sqlite3'
        self.board = Mock()
        self.clock = self.enterContext(patch('factory_alerts.time', return_value=1000))

    def alerts(self, *, goal='goal', **options):
        return Alerts(Store(self.db), 'project', goal, self.board, options)

    def webhook_file(self, url):
        path = self.root / 'private-url'
        path.touch(mode=0o600)
        path.write_text(url + '\n')
        return path

    def test_decisions_are_deduplicated_until_empty_across_restarts(self):
        self.alerts().update(['review'])
        self.board.comment.assert_not_called()
        config = dict(alert_issue=ISSUE)
        self.alerts(**config).update(iter(['review', 'blocked', 'review', 'not an approved reason']))
        alerts = self.alerts(**config)
        alerts.update(['blocked', 'review'])
        alerts.update(['blocked'])
        alerts.update(['review', 'blocked', 'approval'])
        alerts.update(['review'])
        self.alerts(goal='another', **config).update(['review'])
        alerts.update([])
        self.alerts(**config).update(['blocked', 'review'])
        calls = [call.args for call in self.board.comment.call_args_list]
        self.assertEqual([(issue, body) for issue, body, _ in calls], [
            (ISSUE, 'Cupel: Work is blocked. Review needed.'), (ISSUE, 'Cupel: Approval needed.'),
            (ISSUE, 'Cupel: Review needed.'), (ISSUE, 'Cupel: Work is blocked. Review needed.'),
        ])
        self.assertEqual(len({key for _, _, key in calls}), 4)

    def test_failures_back_off_with_same_key_and_cap_across_restarts(self):
        self.board.comment.side_effect = TimeoutError('fixture failure')
        config = dict(alert_issue=ISSUE)
        self.alerts(**config).update(['limit', 'recovery'])
        first = self.board.comment.call_args
        for attempts, delay in enumerate((30, 60, 120, 240, 480, 900, 900), 1):
            alerts = self.alerts(**config)
            self.clock.return_value += delay - 1
            alerts.update(['recovery', 'limit'])
            self.assertEqual(self.board.comment.call_count, attempts)
            self.clock.return_value += 1
            if attempts == 7:
                self.board.comment.side_effect = None
            alerts.update(['limit', 'recovery'])
            self.assertEqual(self.board.comment.call_count, attempts + 1)
            self.assertEqual(self.board.comment.call_args, first)
        self.clock.return_value += 901
        self.alerts(**config).update(['limit', 'recovery'])
        self.assertEqual(self.board.comment.call_count, 8)

    def test_webhook_outage_and_push_have_fixed_payload_and_never_redirect(self):
        fixture = WebhookFixture()
        path = self.webhook_file('https://push.invalid/test?fixture=value')
        with patch('factory_alerts.build_opener', side_effect=lambda *handlers: build_opener(*handlers, fixture)):
            config = dict(alert_issue=ISSUE, alert_url_file=path)
            self.alerts(**config).update(['offline', 'not an approved reason'])
            self.alerts(**config).update(['offline'])
            self.assertEqual(len(fixture.requests), 1)
            self.clock.return_value += 30
            fixture.status = 204
            self.alerts(**config).update(['offline'])
            self.alerts(**config).update(['offline'])
            self.board.comment.assert_not_called()
            self.alerts(**config).update(['review'])
            self.board.comment.assert_called_once()
            self.alerts(goal='push', alert_url_file=path).update(['approval'])
        first, retry, push = fixture.requests
        self.assertEqual(first.get_header('Idempotency-key'), retry.get_header('Idempotency-key'))
        self.assertEqual([request.method for request in fixture.requests], ['POST'] * 3)
        self.assertEqual([json.loads(request.data) for request in (first, retry, push)], [
            {'text': 'Cupel: Factory is offline.'}, {'text': 'Cupel: Factory is offline.'},
            {'text': 'Cupel: Approval needed.'},
        ])

    def test_webhook_requires_private_file_and_https_destination(self):
        path = self.webhook_file('https://push.invalid/')
        with patch('factory_alerts.build_opener') as opener:
            path.chmod(0o644)
            self.alerts(goal='permissions', alert_url_file=path).update(['offline'])
            path.chmod(0o600)
            for url in ('http://push.invalid/', 'https://user@push.invalid/', 'https://push.invalid/#fragment'):
                path.write_text(url)
                self.alerts(goal=url, alert_url_file=path).update(['offline'])
            opener.assert_not_called()
        self.board.comment.assert_not_called()


if __name__ == '__main__':
    unittest.main()
