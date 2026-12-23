"""Phase 6: manual payments (C2B confirmation, Pull Transactions) and matching (AGENTS.md 7.5).
Payloads are the samples in the official documentation (docs/daraja/). No network."""

import json
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from accounts.tests.helpers import make_admin, make_user, sign_in
from audit.models import AuditLog
from payments import jobs, services
from payments.models import Flag, Payment, RawCallback, Source, Status
from payments.providers import base, daraja
from payments.providers.fake import FakeProvider

from .helpers import ALL_FAKE, make_payment
from .test_daraja import SANDBOX, DarajaTestCase, doc_success_callback

C2B_URL = "/hooks/s3cret/d/c2b"
STK_URL = "/hooks/s3cret/d/stk"
PAYBILL = "600200"  # MPESA_PAYBILL_SHORTCODE in the test settings


def doc_c2b(receipt="RKL51ZDR4F", amount="5.00", shortcode=PAYBILL, msisdn="2547 ***** 126"):
    """The documentation's C2B confirmation sample (masked version)."""
    return json.dumps({
        "TransactionType": "Pay Bill", "TransID": receipt, "TransTime": "20231121121325",
        "TransAmount": amount, "BusinessShortCode": shortcode,
        "BillRefNumber": "Sample Transaction", "InvoiceNumber": "", "OrgAccountBalance": "25.00",
        "ThirdPartyTransID": "", "MSISDN": msisdn, "FirstName": "NICHOLAS", "MiddleName": "",
        "LastName": ""}).encode()


def doc_pull_answer(*items, code="1000"):
    """The documentation's Pull Transactions query answer (a list of lists)."""
    return (200, {"ResponseRefID": "26178-42530161-2", "ResponseCode": code,
                  "ResponseMessage": "Success", "Response": [list(items)]})


def pull_item(receipt="yzlyrEsRG1", amount="168.00"):
    return {"transactionId": receipt, "trxDate": "2020-08-05T10:13:00Z", "msisdn": 722000000,
            "sender": "UAT2", "transactiontype": "c2b-pay-bill-debit",
            "billreference": "37207636392", "amount": amount,
            "organizationname": "Daraja Pull API Test"}


@SANDBOX
class C2BParseTests(TestCase):
    def test_documentation_sample(self):
        notice = daraja.DarajaProvider().parse_payment_notice(doc_c2b())
        self.assertEqual(notice.receipt, "RKL51ZDR4F")
        self.assertEqual(notice.amount, 5)
        self.assertEqual(notice.phone, "2547*****126")
        self.assertEqual(notice.channel, "mpesa_paybill")
        self.assertEqual(notice.paid_at.isoformat(), "2023-11-21T12:13:25+03:00")

    def test_till_by_till_or_store_number(self):
        for shortcode in ("600100", "174379"):
            notice = daraja.DarajaProvider().parse_payment_notice(doc_c2b(shortcode=shortcode))
            self.assertEqual(notice.channel, "mpesa_till")

    def test_unknown_shortcode_has_no_channel(self):
        self.assertEqual(daraja.DarajaProvider().parse_payment_notice(
            doc_c2b(shortcode="999999")).channel, "")

    def test_amount_must_be_whole_shillings(self):
        with self.assertRaises(ValueError):
            daraja.DarajaProvider().parse_payment_notice(doc_c2b(amount="5.50"))

    def test_pull_item(self):
        notice = daraja.DarajaProvider().parse_pull_item(
            json.dumps(pull_item()).encode(), "mpesa_paybill")
        self.assertEqual((notice.receipt, notice.amount, notice.phone, notice.channel),
                         ("yzlyrEsRG1", 168, "254722000000", "mpesa_paybill"))

    def test_url_words_safaricom_blocks(self):
        self.assertEqual(daraja.url_problems("https://pay.example.co.ke/hooks/abc/d/c2b"), [])
        self.assertIn("sql", daraja.url_problems("https://pay.example.co.ke/hooks/xSQLx/d/c2b"))


@SANDBOX
class C2BEndpointTests(DarajaTestCase):
    def post(self, body, url=C2B_URL, **extra):
        return self.client.post(url, body, content_type="application/json", **extra)

    def test_customer_pays_without_a_push(self):
        response = self.post(doc_c2b())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ResultCode": "0", "ResultDesc": "Accepted"})
        payment = Payment.objects.get()
        self.assertEqual((payment.source, payment.status, payment.amount, payment.receipt),
                         (Source.MANUAL, Status.PAID, 5, "RKL51ZDR4F"))
        self.assertIsNone(payment.initiated_by)
        self.assertEqual(payment.flag, "")
        raw = RawCallback.objects.get()
        self.assertEqual((raw.kind, raw.payment), ("c2b", payment))

    def test_repeat_notice_appears_once(self):
        self.post(doc_c2b())
        self.post(doc_c2b())
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(RawCallback.objects.count(), 2)
        self.assertEqual(RawCallback.objects.order_by("id").last().error, "duplicate")

    def test_unknown_shortcode_kept_not_applied(self):
        self.post(doc_c2b(shortcode="999999"))
        self.assertFalse(Payment.objects.exists())
        raw = RawCallback.objects.get()
        self.assertIsNone(raw.processed_at)
        self.assertIn("shortcode", raw.error)

    def test_receipt_on_a_payment_with_another_amount_is_not_applied(self):
        make_payment(self.user, channel="mpesa_paybill", status=Status.PAID, amount=9,
                     receipt="RKL51ZDR4F")
        self.post(doc_c2b())
        raw = RawCallback.objects.get()
        self.assertIsNone(raw.processed_at)
        self.assertEqual(Payment.objects.count(), 1)

    def test_wrong_secret_not_found_and_not_stored(self):
        self.assertEqual(self.post(doc_c2b(), url="/hooks/guess/d/c2b").status_code, 404)
        self.assertFalse(RawCallback.objects.exists())

    def test_address_list_enforced(self):
        with self.settings(DARAJA_CALLBACK_IPS=["196.201.214.200"]):
            self.assertEqual(self.post(doc_c2b(), REMOTE_ADDR="203.0.113.9").status_code, 403)
            self.assertFalse(Payment.objects.exists())
            self.assertIn("Refused", RawCallback.objects.get().error)

    def test_validation_accepts_and_keeps_the_body(self):
        response = self.post(doc_c2b(), url="/hooks/s3cret/d/c2b/v")
        self.assertEqual(response.json(), {"ResultCode": "0", "ResultDesc": "Accepted"})
        self.assertFalse(Payment.objects.exists())
        self.assertEqual(RawCallback.objects.get().kind, "c2b_validation")

    # --- matching (7.5) ---------------------------------------------------------------

    def push(self, amount=5, request_id="ws_CO_191220191020363925", **fields):
        return make_payment(self.user, channel="mpesa_paybill", amount=amount,
                            request_id=request_id, **fields)

    def test_push_result_first_then_its_c2b_copy(self):
        push = self.push()
        self.post(doc_success_callback(amount=5, receipt="RKL51ZDR4F"), url=STK_URL)
        self.post(doc_c2b())
        self.assertEqual(Payment.objects.count(), 1)
        push.refresh_from_db()
        self.assertEqual((push.status, push.receipt), (Status.PAID, "RKL51ZDR4F"))
        self.assertEqual(RawCallback.objects.filter(payment=push).count(), 2)

    def test_c2b_first_is_held_then_merged_into_the_push(self):
        push = self.push()
        self.post(doc_c2b())
        manual = Payment.objects.get(source=Source.MANUAL)
        self.assertEqual(manual.flag, Flag.HELD)
        other = make_user("cashier2")
        self.assertFalse(services.claim(payment_id=manual.pk, user=other))

        self.post(doc_success_callback(amount=5, receipt="RKL51ZDR4F"), url=STK_URL)
        push.refresh_from_db()
        manual.refresh_from_db()
        self.assertEqual((push.status, push.receipt), (Status.PAID, "RKL51ZDR4F"))
        self.assertEqual((manual.flag, manual.merged_into, manual.receipt),
                         (Flag.MERGED, push, None))
        # The push stays reserved for its cashier; the copy can never be claimed.
        self.assertFalse(services.claim(payment_id=manual.pk, user=other))
        self.assertFalse(services.claim(payment_id=push.pk, user=other))
        self.assertTrue(services.claim(payment_id=push.pk, user=self.user))
        self.assertTrue(AuditLog.objects.filter(action="manual_payment_merged").exists())

    def test_hold_released_when_the_push_fails(self):
        self.push()
        self.post(doc_c2b())
        manual = Payment.objects.get(source=Source.MANUAL)
        from .test_daraja import doc_failure_callback
        self.post(doc_failure_callback(), url=STK_URL)
        manual.refresh_from_db()
        self.assertEqual(manual.flag, "")
        self.assertTrue(services.claim(payment_id=manual.pk, user=make_user("cashier2")))

    def test_other_amount_or_channel_is_not_held(self):
        self.push(amount=6)
        make_payment(self.user, channel="mpesa_till", amount=5, phone="254700000001")
        self.post(doc_c2b())
        self.assertEqual(Payment.objects.get(source=Source.MANUAL).flag, "")

    def test_push_sent_after_the_payment_does_not_hold_it(self):
        self.push(created_at=timezone.now() + timedelta(seconds=60))
        self.post(doc_c2b())
        self.assertEqual(Payment.objects.get(source=Source.MANUAL).flag, "")

    def test_push_paid_by_query_keeps_the_notice_held_until_its_late_result(self):
        push = self.push(status=Status.PAID, receipt=None, paid_at=timezone.now())
        self.post(doc_c2b())
        manual = Payment.objects.get(source=Source.MANUAL)
        self.assertEqual(manual.flag, Flag.HELD)
        self.post(doc_success_callback(amount=5, receipt="RKL51ZDR4F"), url=STK_URL)
        push.refresh_from_db()
        manual.refresh_from_db()
        self.assertEqual(push.receipt, "RKL51ZDR4F")
        self.assertEqual(manual.merged_into, push)

    def test_claimed_notice_is_never_merged(self):
        push = self.push()
        manual = make_payment(None, source=Source.MANUAL, channel="mpesa_paybill", amount=5,
                              status=Status.PAID, receipt="RKL51ZDR4F", phone="")
        services.claim(payment_id=manual.pk, user=make_user("cashier2"))
        self.post(doc_success_callback(amount=5, receipt="RKL51ZDR4F"), url=STK_URL)
        push.refresh_from_db()
        self.assertEqual(push.flag, Flag.RECEIPT_CONFLICT)
        self.assertNotEqual(push.status, Status.PAID)

    def test_receipt_race_is_retried_once(self):
        raw = RawCallback.objects.create(provider="daraja", kind="c2b", body=doc_c2b())
        real, calls = services.apply_notice, []

        def lose_the_race_once(notice):
            calls.append(notice)
            if len(calls) == 1:
                raise IntegrityError("duplicate key value violates unique constraint")
            return real(notice)

        with mock.patch.object(services, "apply_notice", side_effect=lose_the_race_once):
            services.process_raw(raw, daraja.DarajaProvider())
        self.assertEqual(len(calls), 2)
        self.assertIsNotNone(raw.processed_at)
        self.assertEqual(Payment.objects.count(), 1)


@SANDBOX
class AdminHoldDecisionTests(DarajaTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.push = make_payment(self.user, channel="mpesa_paybill", amount=5,
                                 status=Status.PAID, receipt=None, paid_at=timezone.now())
        self.client.post(C2B_URL, doc_c2b(), content_type="application/json")
        self.manual = Payment.objects.get(source=Source.MANUAL)

    def test_admin_merges_into_a_push_paid_by_query(self):
        sign_in(self.client, self.admin)
        page = self.client.get(f"/payments/{self.manual.pk}")
        self.assertContains(page, f"merge:{self.push.pk}")
        response = self.client.post(f"/payments/{self.manual.pk}/hold", {
            "decision": f"merge:{self.push.pk}", "reason": "Same phone on the statement"})
        self.assertRedirects(response, f"/payments/{self.push.pk}")
        self.push.refresh_from_db()
        self.manual.refresh_from_db()
        self.assertEqual(self.push.receipt, "RKL51ZDR4F")
        self.assertEqual(self.manual.flag, Flag.MERGED)

    def test_admin_releases_as_a_separate_payment(self):
        sign_in(self.client, self.admin)
        self.client.post(f"/payments/{self.manual.pk}/hold", {
            "decision": "release", "reason": "Different customer on the statement"})
        self.manual.refresh_from_db()
        self.assertEqual(self.manual.flag, "")
        self.assertTrue(AuditLog.objects.filter(action="manual_hold_released",
                                                actor=self.admin).exists())

    def test_reason_required(self):
        sign_in(self.client, self.admin)
        response = self.client.post(f"/payments/{self.manual.pk}/hold", {"decision": "release"})
        self.assertEqual(response.status_code, 400)
        self.manual.refresh_from_db()
        self.assertEqual(self.manual.flag, Flag.HELD)

    def test_cashier_cannot_decide(self):
        sign_in(self.client, self.user)
        response = self.client.post(f"/payments/{self.manual.pk}/hold", {
            "decision": "release", "reason": "I think it is separate"})
        self.assertEqual(response.status_code, 403)
        self.manual.refresh_from_db()
        self.assertEqual(self.manual.flag, Flag.HELD)

    def test_cannot_merge_into_a_push_with_its_own_receipt(self):
        other = make_payment(self.user, channel="mpesa_paybill", amount=5, status=Status.PAID,
                             phone="254700000009")
        with self.assertRaises(services.ResolveError):
            services.merge_by_admin(manual_id=self.manual.pk, push_id=other.pk,
                                    admin=self.admin, reason="wrong one")


@ALL_FAKE
class UnclaimedScreenTests(TestCase):
    def setUp(self):
        self.cashier = make_user()
        sign_in(self.client, self.cashier)

    def notice(self, amount=700, channel="kcb"):
        raw = services.receive_callback(FakeProvider(), "notice",
                                        body=FakeProvider.notice_body(channel=channel, amount=amount))
        return raw.payment

    def test_lists_only_unsettled_manual_payments(self):
        waiting = self.notice(700)
        settled = self.notice(800)
        services.claim(payment_id=settled.pk, user=self.cashier)
        make_payment(self.cashier, status=Status.PAID, amount=900)  # a push, not listed
        page = self.client.get("/payments/unclaimed")
        self.assertEqual(list(page.context["rows"]), [waiting])

    def test_search_by_amount(self):
        self.notice(700)
        other = self.notice(1234)
        page = self.client.get("/payments/unclaimed", {"q": "1,234"})
        self.assertEqual(list(page.context["rows"]), [other])

    def test_any_cashier_settles_once(self):
        payment = self.notice()
        self.client.post(f"/payments/{payment.pk}/claim", {"pos_receipt_no": "POS-9"})
        payment.refresh_from_db()
        self.assertEqual(payment.claimed_by, self.cashier)
        second = make_user("cashier2")
        self.assertFalse(services.claim(payment_id=payment.pk, user=second))

    def test_held_payment_shows_and_refuses_settling(self):
        make_payment(self.cashier, amount=700)  # open push on kcb, same amount
        payment = self.notice(700)
        self.assertEqual(payment.flag, Flag.HELD)
        self.assertContains(self.client.get("/payments/unclaimed"), "Held for admin")
        self.client.post(f"/payments/{payment.pk}/claim", {})
        payment.refresh_from_db()
        self.assertIsNone(payment.claimed_by)

    def test_rows_partial_for_refresh(self):
        payment = self.notice()
        self.assertContains(self.client.get("/payments/unclaimed/rows"), payment.receipt)

    def test_test_mode_customer_pays(self):
        self.client.post("/payments/simulate-notice", {"amount": 450, "channel": "kcb"})
        payment = Payment.objects.get(source=Source.MANUAL)
        self.assertEqual((payment.amount, payment.status), (450, Status.PAID))

    def test_simulate_refused_outside_test_mode(self):
        with self.settings(PAYMENT_PROVIDER_MODE="sandbox"):
            response = self.client.post("/payments/simulate-notice", {"amount": 450, "channel": "kcb"})
        self.assertEqual(response.status_code, 404)


@SANDBOX
class PullTests(DarajaTestCase):
    def test_recovers_only_missing_payments(self):
        make_payment(None, source=Source.MANUAL, channel="mpesa_paybill", amount=168,
                     status=Status.PAID, receipt="KNOWN00001", phone="")
        fake = self.http(doc_pull_answer(pull_item("KNOWN00001"), pull_item("NEWONE0001")),
                         (200, {"ResponseCode": "1001", "Response": [[]]}))
        counts = jobs.pull_recent("mpesa_paybill", hours=3)
        self.assertEqual((counts["fetched"], counts["known"], counts["added"]), (2, 1, 1))
        added = Payment.objects.get(receipt="NEWONE0001")
        self.assertEqual((added.source, added.amount, added.phone),
                         (Source.MANUAL, 168, "254722000000"))
        body = fake.posts()[0]["body"]
        self.assertEqual(set(body), {"ShortCode", "StartDate", "EndDate", "OffSetValue"})
        self.assertEqual(body["ShortCode"], PAYBILL)
        self.assertTrue(fake.posts()[0]["url"].endswith("/pulltransactions/v1/query"))
        self.assertEqual(fake.posts()[1]["body"]["OffSetValue"], "2")

    def test_running_again_adds_nothing(self):
        self.http(doc_pull_answer(pull_item()), (200, {"ResponseCode": "1001"}),
                  doc_pull_answer(pull_item()), (200, {"ResponseCode": "1001"}))
        jobs.pull_recent("mpesa_paybill", hours=3)
        counts = jobs.pull_recent("mpesa_paybill", hours=3)
        self.assertEqual(counts["added"], 0)
        self.assertEqual(Payment.objects.count(), 1)

    def test_bad_item_left_for_the_admin_once(self):
        self.http(doc_pull_answer(pull_item(amount="1.50")), (200, {"ResponseCode": "1001"}),
                  doc_pull_answer(pull_item(amount="1.50")), (200, {"ResponseCode": "1001"}))
        self.assertEqual(jobs.pull_recent("mpesa_paybill", hours=3)["problems"], 1)
        self.assertEqual(jobs.pull_recent("mpesa_paybill", hours=3)["known"], 1)
        self.assertEqual(RawCallback.objects.filter(kind="pull").count(), 1)
        self.assertFalse(Payment.objects.exists())

    def test_refusal_is_an_error(self):
        self.http((400, {"errorCode": "400.001", "errorMessage": "Invalid ShortCode"}))
        with self.assertRaises(CommandError):
            call_command("pull_transactions", "mpesa_paybill", stdout=StringIO())


@SANDBOX
class RegisterCommandTests(DarajaTestCase):
    def test_c2b_registration_as_documented(self):
        fake = self.http((200, {"OriginatorCoversationID": "6e86-45dd-91ac-fd5d4178ab523408729",
                                "ResponseCode": "0", "ResponseDescription": "Success"}))
        out = StringIO()
        call_command("daraja_register", "mpesa_paybill", stdout=out)
        post = fake.posts()[0]
        self.assertTrue(post["url"].endswith("/mpesa/c2b/v2/registerurl"))
        self.assertEqual(post["body"], {
            "ShortCode": PAYBILL, "ResponseType": "Completed",
            "ConfirmationURL": "https://pay.example.co.ke/hooks/s3cret/d/c2b",
            "ValidationURL": "https://pay.example.co.ke/hooks/s3cret/d/c2b/v"})
        self.assertIn("registered", out.getvalue())
        self.assertNotIn("s3cret", out.getvalue())

    def test_pull_registration(self):
        fake = self.http((200, {"ResponseRefID": "x", "ResponseStatus": "1000", "ShortCode": PAYBILL,
                                "ResponseDescription": "Shortcode Registered Successfully"}))
        call_command("daraja_register", "mpesa_paybill", "--pull",
                     "--nominated-number", "0722000000", stdout=StringIO())
        body = fake.posts()[0]["body"]
        self.assertEqual(body["RequestType"], "Pull")
        self.assertEqual(body["CallBackURL"], "https://pay.example.co.ke/hooks/s3cret/d/pull")

    def test_secret_with_a_blocked_word_is_refused(self):
        self.http()
        with self.settings(CALLBACK_SECRET="mySQLsecret"):
            with self.assertRaises(CommandError):
                call_command("daraja_register", "mpesa_paybill", stdout=StringIO())

    def test_production_needs_yes(self):
        self.http()
        with self.settings(PAYMENT_PROVIDER_MODE="production"):
            with self.assertRaises(CommandError):
                call_command("daraja_register", "mpesa_paybill", stdout=StringIO())

    def test_refusal_reported(self):
        self.http((500, {"errorCode": "500.003.1001", "errorMessage": "Urls are already registered."}))
        with self.assertRaises(CommandError):
            call_command("daraja_register", "mpesa_paybill", stdout=StringIO())


class NoticeInterfaceTests(TestCase):
    def test_notice_without_channel_refused(self):
        with self.assertRaises(ValueError):
            services.apply_notice(base.PaymentNotice("R1", 5, "", timezone.now()))
