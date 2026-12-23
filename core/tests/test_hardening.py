"""Phase 8: rate limits, alerts, the full health check and HSTS."""

import json
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.tests.helpers import make_user, sign_in
from core import alerts
from core.models import MonitorState
from payments import watch
from payments.models import Flag, RawCallback, Status
from payments.tests.helpers import ALL_FAKE, make_payment

LIMITS_ON = override_settings(SMPAY_RATE_LIMITS=True)
TELEGRAM = override_settings(TELEGRAM_BOT_TOKEN="123:abc", TELEGRAM_CHAT_ID="42",
                             PUBLIC_BASE_URL="https://pay.example.co.ke")


class Sent:
    """Stands in for urllib.request.urlopen and records the Telegram calls."""

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, request, timeout):
        if self.fail:
            raise OSError("network down")
        self.calls.append({"url": request.full_url, "body": json.loads(request.data)})
        response = mock.MagicMock(status=200)
        response.__enter__.return_value = response
        return response


@LIMITS_ON
class RateLimitTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_login_limited_per_address(self):
        for _ in range(20):
            self.assertEqual(self.client.post("/login", {"username": "x", "password": "y"}).status_code, 200)
        response = self.client.post("/login", {"username": "x", "password": "y"})
        self.assertEqual(response.status_code, 429)
        other = self.client.post("/login", {"username": "x", "password": "y"}, REMOTE_ADDR="10.9.9.9")
        self.assertEqual(other.status_code, 200)

    def test_login_page_itself_never_limited(self):
        for _ in range(25):
            self.client.post("/login", {"username": "x", "password": "y"})
        self.assertEqual(self.client.get("/login").status_code, 200)

    @ALL_FAKE
    def test_stk_sends_limited_per_cashier(self):
        user = make_user()
        sign_in(self.client, user)
        codes = [self.client.post("/payments/stk", {}).status_code for _ in range(13)]
        self.assertEqual(codes[:12], [400] * 12)  # empty form: refused, but counted
        self.assertEqual(codes[12], 429)

    def test_off_switch(self):
        with self.settings(SMPAY_RATE_LIMITS=False):
            for _ in range(25):
                response = self.client.post("/login", {"username": "x", "password": "y"})
        self.assertEqual(response.status_code, 200)


@TELEGRAM
class AlertTests(TestCase):
    def test_message_sent_to_the_chat(self):
        sent = Sent()
        with mock.patch("urllib.request.urlopen", sent):
            self.assertTrue(alerts.send("hello"))
        self.assertEqual(sent.calls[0]["url"], "https://api.telegram.org/bot123:abc/sendMessage")
        self.assertEqual(sent.calls[0]["body"]["chat_id"], "42")
        self.assertEqual(sent.calls[0]["body"]["text"], "Till helper: hello")

    def test_network_failure_never_raises(self):
        with mock.patch("urllib.request.urlopen", Sent(fail=True)):
            self.assertFalse(alerts.send("hello"))

    def test_not_configured_sends_nothing(self):
        sent = Sent()
        with self.settings(TELEGRAM_BOT_TOKEN=""), mock.patch("urllib.request.urlopen", sent):
            self.assertFalse(alerts.send("hello"))
        self.assertEqual(sent.calls, [])


@TELEGRAM
@ALL_FAKE
class WatchTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.now = timezone.now()

    def run_watch(self, now=None):
        sent = Sent()
        with mock.patch("urllib.request.urlopen", sent):
            topics = watch.check_and_alert(now or self.now)
        return topics, [c["body"]["text"] for c in sent.calls]

    def test_nothing_wrong_nothing_sent(self):
        make_payment(self.user, status=Status.PAID)
        self.assertEqual(self.run_watch(), ([], []))

    def test_unconfirmed_after_ten_minutes(self):
        make_payment(self.user, status=Status.UNCONFIRMED,
                     created_at=self.now - timedelta(minutes=5))
        self.assertEqual(self.run_watch()[0], [])
        old = make_payment(self.user, status=Status.UNCONFIRMED, phone="254700000002",
                           created_at=self.now - timedelta(minutes=11))
        topics, texts = self.run_watch()
        self.assertEqual(topics, ["unconfirmed"])
        self.assertIn(f"#{old.pk}", texts[0])
        self.assertIn("https://pay.example.co.ke/payments/unresolved", texts[0])
        self.assertNotIn(old.phone, texts[0])

    def test_same_problem_not_repeated_until_it_changes_or_hours_pass(self):
        make_payment(self.user, status=Status.UNCONFIRMED, flag=Flag.AMOUNT_MISMATCH,
                     reported_amount=9)
        self.assertEqual(self.run_watch()[0], ["flagged"])
        self.assertEqual(self.run_watch(self.now + timedelta(minutes=1))[0], [])
        make_payment(self.user, status=Status.FAILED, flag=Flag.RECEIPT_CONFLICT,
                     phone="254700000003")
        self.assertEqual(self.run_watch(self.now + timedelta(minutes=2))[0], ["flagged"])
        self.assertEqual(self.run_watch(self.now + timedelta(hours=7))[0], ["flagged"])

    def test_unmatched_callbacks(self):
        RawCallback.objects.create(provider="daraja", kind="stk", body=b"{}", error="bad")
        self.assertEqual(self.run_watch()[0], ["unmatched"])

    def test_cleared_problem_alerts_again_when_it_returns(self):
        raw = RawCallback.objects.create(provider="daraja", kind="stk", body=b"{}", error="bad")
        self.run_watch()
        RawCallback.objects.filter(pk=raw.pk).update(processed_at=self.now)
        self.assertEqual(self.run_watch(self.now + timedelta(minutes=1))[0], [])
        RawCallback.objects.filter(pk=raw.pk).update(processed_at=None)
        self.assertEqual(self.run_watch(self.now + timedelta(minutes=2))[0], ["unmatched"])

    def test_sweep_beats_and_alerts(self):
        RawCallback.objects.create(provider="daraja", kind="stk", body=b"{}", error="bad")
        out = StringIO()
        with mock.patch("urllib.request.urlopen", Sent()):
            call_command("sweep", stdout=out)
        self.assertIn("alerts_sent=1", out.getvalue())
        self.assertLess(watch.sweep_age_seconds(), 5)


class FullHealthTests(TestCase):
    def test_fails_until_the_sweep_has_run(self):
        response = self.client.get("/healthz/full")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "sweep_not_running")

    def test_ok_with_a_recent_sweep(self):
        watch.beat()
        response = self.client.get("/healthz/full")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_stale_sweep_fails(self):
        MonitorState.objects.create(key=watch.HEARTBEAT,
                                    updated_at=timezone.now() - timedelta(minutes=6))
        self.assertEqual(self.client.get("/healthz/full").status_code, 503)

    def test_plain_healthz_unaffected(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
