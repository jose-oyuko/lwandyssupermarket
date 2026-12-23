"""Daraja (M-Pesa Express) against the samples in the official documentation (docs/daraja/).
No network: HTTP is replaced by FakeDaraja."""

import json
import uuid
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings

from accounts.tests.helpers import make_user
from payments import channels, jobs, services
from payments.models import Flag, Payment, RawCallback, Status
from payments.providers import base, daraja

from .helpers import make_payment

DOC_PASSKEY = "bfb279f9aa9bdbcf158e97dd71a467cd2e0c893059b10f78e6b72ada1ed2c919"
DOC_PASSWORD = ("MTc0Mzc5YmZiMjc5ZjlhYTliZGJjZjE1OGU5N2RkNzFhNDY3Y2QyZTBjODkzMDU5YjEwZjc4ZTZi"
                "NzJhZGExZWQyYzkxOTIwMTYwMjE2MTY1NjI3")

CHANNEL_SETTINGS = {
    "MPESA_TILL_CONSUMER_KEY": "till-key", "MPESA_TILL_CONSUMER_SECRET": "till-secret",
    "MPESA_TILL_STORE_NUMBER": "174379", "MPESA_TILL_NUMBER": "600100",
    "MPESA_TILL_PASSKEY": DOC_PASSKEY,
    "MPESA_PAYBILL_CONSUMER_KEY": "pb-key", "MPESA_PAYBILL_CONSUMER_SECRET": "pb-secret",
    "MPESA_PAYBILL_SHORTCODE": "600200", "MPESA_PAYBILL_PASSKEY": DOC_PASSKEY,
    "MPESA_PAYBILL_ACCOUNT_REFERENCE": "LwandysSupermarket",
}

SANDBOX = override_settings(
    PAYMENT_PROVIDER_MODE="sandbox", CALLBACK_SECRET="s3cret",
    PUBLIC_BASE_URL="https://pay.example.co.ke", DARAJA_BASE_URL="https://sandbox.safaricom.co.ke",
    DARAJA_CALLBACK_IPS=[], PAYMENT_CHANNEL_SETTINGS=CHANNEL_SETTINGS, DEFAULT_CHANNEL="kcb",
)

ACCEPTED = (200, {"MerchantRequestID": "29115-34620561-1",
                  "CheckoutRequestID": "ws_CO_191220191020363925", "ResponseCode": "0",
                  "ResponseDescription": "Success. Request accepted for processing",
                  "CustomerMessage": "Success. Request accepted for processing"})


def doc_success_callback(request_id="ws_CO_191220191020363925", amount=1.00, receipt="NLJ7RT61SV"):
    """The documentation's "Result Body" sample."""
    return json.dumps({"Body": {"stkCallback": {
        "MerchantRequestID": "29115-34620561-1", "CheckoutRequestID": request_id,
        "ResultCode": 0, "ResultDesc": "The service request is processed successfully.",
        "CallbackMetadata": {"Item": [
            {"Name": "Amount", "Value": amount},
            {"Name": "MpesaReceiptNumber", "Value": receipt},
            {"Name": "TransactionDate", "Value": 20191219102115},
            {"Name": "PhoneNumber", "Value": 254708374149}]}}}}).encode()


def doc_failure_callback(request_id="ws_CO_191220191020363925", code=1032,
                         desc="Request canceled by user."):
    """The documentation's "Unsuccessful results body structure" sample."""
    return json.dumps({"Body": {"stkCallback": {
        "MerchantRequestID": "29115-34620561-1", "CheckoutRequestID": request_id,
        "ResultCode": code, "ResultDesc": desc}}}).encode()


class FakeDaraja:
    """Stands in for the HTTP call. Token requests always succeed unless token= is given."""

    def __init__(self, *answers, token=(200, {"access_token": "tok", "expires_in": "3599"})):
        self.answers, self.token, self.calls = list(answers), token, []

    def __call__(self, method, url, *, headers, body=None, timeout):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": body})
        answer = self.token if "/oauth/" in url else self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def posts(self):
        return [c for c in self.calls if c["method"] == "POST"]


class DarajaTestCase(TestCase):
    def setUp(self):
        daraja._TokenCache.clear()
        self.user = make_user()

    def http(self, *answers, **kwargs):
        fake = FakeDaraja(*answers, **kwargs)
        patcher = mock.patch.object(daraja, "_http", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def send(self, channel="mpesa_till", amount=500, phone="254708374149"):
        return services.start_stk(user=self.user, channel=channel, amount=amount, phone=phone,
                                  form_token=uuid.uuid4())


class PasswordTests(TestCase):
    def test_matches_the_documentation_sample(self):
        self.assertEqual(daraja.password("174379", DOC_PASSKEY, "20160216165627"), DOC_PASSWORD)

    def test_timestamp_format(self):
        self.assertRegex(daraja.timestamp(), r"^20\d{12}$")


@SANDBOX
class ChannelSettingsTests(TestCase):
    def test_both_mpesa_channels_enabled_with_full_settings(self):
        self.assertEqual(channels.enabled_channels(), ["mpesa_paybill", "mpesa_till"])

    def test_missing_setting_disables_only_that_channel(self):
        partial = {**CHANNEL_SETTINGS, "MPESA_TILL_PASSKEY": ""}
        with self.settings(PAYMENT_CHANNEL_SETTINGS=partial):
            self.assertEqual(channels.enabled_channels(), ["mpesa_paybill"])

    def test_no_public_address_no_channels(self):
        with self.settings(PUBLIC_BASE_URL=""):
            self.assertEqual(channels.enabled_channels(), [])

    def test_production_needs_the_safaricom_address_list(self):
        with self.settings(PAYMENT_PROVIDER_MODE="production"):
            self.assertEqual(channels.enabled_channels(), [])
            with self.settings(DARAJA_CALLBACK_IPS=["196.201.214.200"]):
                self.assertEqual(len(channels.enabled_channels()), 2)

    def test_kcb_still_first_when_enabled(self):
        with self.settings(PAYMENT_PROVIDER_MODE="fake", FAKE_CHANNELS=["mpesa_till", "kcb"]):
            self.assertEqual(channels.enabled_channels()[0], "kcb")


@SANDBOX
class InitiateTests(DarajaTestCase):
    def test_till_request_as_documented(self):
        fake = self.http(ACCEPTED)
        payment = self.send()
        self.assertEqual((payment.status, payment.request_id),
                         (Status.PENDING, "ws_CO_191220191020363925"))
        call = fake.posts()[0]
        body = call["body"]
        self.assertEqual(call["url"], "https://sandbox.safaricom.co.ke/mpesa/stkpush/v1/processrequest")
        self.assertEqual(call["headers"]["Authorization"], "Bearer tok")
        self.assertEqual(body["TransactionType"], "CustomerBuyGoodsOnline")
        self.assertEqual((body["BusinessShortCode"], body["PartyB"]), ("174379", "600100"))
        self.assertEqual((body["PartyA"], body["PhoneNumber"]), ("254708374149", "254708374149"))
        self.assertEqual(body["Amount"], 500)
        self.assertEqual(body["CallBackURL"], "https://pay.example.co.ke/hooks/s3cret/d/stk")
        self.assertEqual(body["Password"], daraja.password("174379", DOC_PASSKEY, body["Timestamp"]))
        self.assertLessEqual(len(body["AccountReference"]), 12)
        self.assertTrue(1 <= len(body["TransactionDesc"]) <= 13)

    def test_paybill_request(self):
        fake = self.http(ACCEPTED)
        self.send(channel="mpesa_paybill")
        body = fake.posts()[0]["body"]
        self.assertEqual(body["TransactionType"], "CustomerPayBillOnline")
        self.assertEqual((body["BusinessShortCode"], body["PartyB"]), ("600200", "600200"))
        self.assertEqual(body["AccountReference"], "LwandysSuper")  # cut to 12 characters

    def test_token_is_reused(self):
        fake = self.http(ACCEPTED, (200, {**ACCEPTED[1], "CheckoutRequestID": "ws_CO_2"}))
        self.send(phone="254708374149")
        self.send(phone="254708374150")
        self.assertEqual(sum("/oauth/" in c["url"] for c in fake.calls), 1)

    def test_bad_request_fails(self):
        self.http((400, {"requestId": "x", "errorCode": "400.002.05",
                         "errorMessage": "Invalid Request Payload"}))
        payment = self.send()
        self.assertEqual((payment.status, payment.result_code), (Status.FAILED, "400.002.05"))

    def test_server_error_is_unconfirmed_not_failed(self):
        self.http((500, {}))
        self.assertEqual(self.send().status, Status.UNCONFIRMED)

    def test_no_answer_is_unconfirmed_and_not_retried(self):
        fake = self.http(daraja.TransportError("timed out"))
        self.assertEqual(self.send().status, Status.UNCONFIRMED)
        self.assertEqual(len(fake.posts()), 1)

    def test_refused_token_means_nothing_was_sent(self):
        fake = self.http(token=(400, {"errorCode": "400.008.01"}))
        payment = self.send()
        self.assertEqual((payment.status, payment.result_code), (Status.FAILED, "auth_failed"))
        self.assertEqual(fake.posts(), [])


@SANDBOX
class QueryTests(DarajaTestCase):
    def setUp(self):
        super().setUp()
        self.payment = make_payment(self.user, channel="mpesa_till",
                                    request_id="ws_CO_13012021093521236557")

    def query(self, *answers):
        fake = self.http(*answers)
        return daraja.DarajaProvider("mpesa_till").query(self.payment), fake

    def test_documented_success(self):
        outcome, fake = self.query((200, {
            "ResponseCode": "0", "ResponseDescription": "The service request has been accepted successfully",
            "MerchantRequestID": "22205-34066-1", "CheckoutRequestID": "ws_CO_13012021093521236557",
            "ResultCode": "0", "ResultDesc": "The service request is processed successfully."}))
        self.assertEqual(outcome, base.PAID)
        self.assertEqual(fake.posts()[0]["body"]["CheckoutRequestID"], "ws_CO_13012021093521236557")

    def test_cancelled(self):
        outcome, _ = self.query((200, {"ResponseCode": "0", "ResultCode": "1032",
                                       "ResultDesc": "Request canceled by the user"}))
        self.assertEqual(outcome, base.FAILED)

    def test_anything_else_is_still_pending(self):
        for answer in [(500, {"errorCode": "500.001.1001"}), (200, {}), (404, {}),
                       daraja.TransportError("down")]:
            with self.subTest(answer=answer):
                outcome, _ = self.query(answer)
                self.assertEqual(outcome, base.PENDING)

    def test_sweep_resolves_through_the_query(self):
        self.http((200, {"ResponseCode": "0", "ResultCode": "2001",
                         "ResultDesc": "The initiator information is invalid."}))
        jobs.check_payment(self.payment.pk,
                           now=self.payment.created_at + __import__("datetime").timedelta(seconds=40))
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Status.FAILED)


@SANDBOX
class CallbackEndpointTests(DarajaTestCase):
    URL = "/hooks/s3cret/d/stk"

    def setUp(self):
        super().setUp()
        self.payment = make_payment(self.user, channel="mpesa_till", amount=1,
                                    request_id="ws_CO_191220191020363925")

    def post(self, body, url=None, **extra):
        return self.client.post(url or self.URL, body, content_type="application/json", **extra)

    def test_success(self):
        response = self.post(doc_success_callback())
        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.receipt), (Status.PAID, "NLJ7RT61SV"))
        raw = RawCallback.objects.get()
        self.assertEqual(json.loads(bytes(raw.body))["Body"]["stkCallback"]["ResultCode"], 0)
        self.assertNotIn("cookie", {k.lower() for k in raw.headers})

    def test_cancel(self):
        self.post(doc_failure_callback())
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.result_code), (Status.FAILED, "1032"))

    def test_wrong_pin(self):
        self.post(doc_failure_callback(code=2001, desc="The initiator information is invalid."))
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.result_code), (Status.FAILED, "2001"))

    def test_duplicate_changes_nothing(self):
        self.post(doc_success_callback())
        self.payment.refresh_from_db()
        stamp = self.payment.updated_at
        self.post(doc_success_callback())
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.updated_at, stamp)

    def test_amount_not_matching_is_flagged(self):
        self.post(doc_success_callback(amount=10.5))
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.flag),
                         (Status.UNCONFIRMED, Flag.AMOUNT_MISMATCH))

    def test_unknown_checkout_request_is_kept_not_applied(self):
        self.post(doc_success_callback(request_id="ws_CO_unknown"))
        self.assertIn(services.UNKNOWN_REQUEST_ERROR, RawCallback.objects.get().error)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Status.PENDING)

    def test_wrong_secret_is_not_found_and_not_stored(self):
        self.assertEqual(self.post(doc_success_callback(), url="/hooks/guess/d/stk").status_code, 404)
        self.assertFalse(RawCallback.objects.exists())

    def test_get_is_refused(self):
        self.assertEqual(self.client.get(self.URL).status_code, 405)

    def test_address_list_enforced_when_set(self):
        with self.settings(DARAJA_CALLBACK_IPS=["196.201.214.200"]):
            refused = self.post(doc_success_callback(), REMOTE_ADDR="203.0.113.9")
            self.assertEqual(refused.status_code, 403)
            raw = RawCallback.objects.get()
            self.assertIsNone(raw.processed_at)
            self.assertIn("Refused", raw.error)
            self.payment.refresh_from_db()
            self.assertEqual(self.payment.status, Status.PENDING)

            self.post(doc_success_callback(), REMOTE_ADDR="196.201.214.200")
            self.payment.refresh_from_db()
            self.assertEqual(self.payment.status, Status.PAID)

    def test_production_without_address_list_accepts_nothing(self):
        with self.settings(PAYMENT_PROVIDER_MODE="production"):
            self.assertEqual(self.post(doc_success_callback()).status_code, 403)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Status.PENDING)


@SANDBOX
class CheckCommandTests(DarajaTestCase):
    def test_reports_token_without_printing_secrets(self):
        self.http()
        out = StringIO()
        call_command("daraja_check", "mpesa_till", stdout=out)
        text = out.getvalue()
        self.assertIn("access token received", text)
        self.assertNotIn("till-secret", text)
        self.assertNotIn(DOC_PASSKEY, text)

    def test_missing_settings_reported(self):
        from django.core.management import CommandError
        with self.settings(PAYMENT_CHANNEL_SETTINGS={**CHANNEL_SETTINGS, "MPESA_TILL_PASSKEY": ""}):
            with self.assertRaises(CommandError):
                call_command("daraja_check", "mpesa_till", stdout=StringIO())
