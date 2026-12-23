from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.tests.helpers import make_admin, make_user, sign_in
from audit.models import AuditLog
from payments import jobs, services
from payments.models import Flag, Payment, RawCallback, Status
from payments.providers import base
from payments.providers.fake import FakeProvider

from .helpers import ALL_FAKE, make_payment


def aged(payment, seconds):
    """The time `seconds` after the payment was created."""
    return payment.created_at + timedelta(seconds=seconds)


def answer(outcome=None, **kwargs):
    return mock.patch.object(FakeProvider, "query", return_value=outcome, **kwargs)


@ALL_FAKE
class CheckPaymentTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.payment = make_payment(self.user)

    def check(self, seconds):
        result = jobs.check_payment(self.payment.pk, now=aged(self.payment, seconds))
        self.payment.refresh_from_db()
        return result

    def test_provider_says_paid(self):
        with answer(base.PAID):
            self.assertEqual(self.check(40), jobs.RESOLVED_PAID)
        self.assertEqual(self.payment.status, Status.PAID)
        self.assertIsNone(self.payment.receipt)  # a status query gives no receipt

    def test_receipt_added_when_the_late_callback_comes(self):
        with answer(base.PAID):
            self.check(40)
        services.receive_callback(FakeProvider(), "stk",
                                  body=FakeProvider.stk_body(self.payment, "paid", receipt="QX1"))
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.receipt), (Status.PAID, "QX1"))

    def test_provider_says_failed(self):
        with answer(base.FAILED):
            self.assertEqual(self.check(40), jobs.RESOLVED_FAILED)
        self.assertEqual(self.payment.status, Status.FAILED)

    def test_still_pending_then_unconfirmed_after_the_timeout(self):
        with answer(base.PENDING):
            self.assertEqual(self.check(40), jobs.STILL_WAITING)
            self.assertEqual(self.payment.status, Status.PENDING)
            self.assertEqual(self.check(100), jobs.NOW_UNCONFIRMED)
        self.assertEqual(self.payment.status, Status.UNCONFIRMED)

    def test_unconfirmed_is_still_asked_and_resolves(self):
        services.mark_unconfirmed(self.payment)
        with answer(base.PAID):
            self.assertEqual(self.check(600), jobs.RESOLVED_PAID)

    def test_a_failed_question_is_not_a_failure(self):
        with answer(side_effect=TimeoutError):
            self.check(100)
        self.assertEqual(self.payment.status, Status.UNCONFIRMED)

    def test_flagged_payment_is_left_for_the_admin(self):
        Payment.objects.filter(pk=self.payment.pk).update(flag=Flag.AMOUNT_MISMATCH,
                                                          status=Status.UNCONFIRMED)
        with answer(base.PAID) as query:
            self.assertEqual(self.check(100), jobs.SKIPPED)
        query.assert_not_called()

    def test_interrupted_initiate_is_never_sent_again(self):
        Payment.objects.filter(pk=self.payment.pk).update(status=Status.INITIATING, request_id=None)
        with mock.patch.object(FakeProvider, "initiate") as initiate:
            self.assertEqual(self.check(60), jobs.STILL_WAITING)
            self.assertEqual(self.check(130), jobs.NOW_UNCONFIRMED)
        initiate.assert_not_called()
        self.assertEqual(self.payment.status, Status.UNCONFIRMED)


@override_settings(PAYMENT_PROVIDER_MODE="sandbox")
class NoQueryProviderTests(TestCase):
    """A channel whose provider has no status query (KCB, if 7.3 confirms it)."""

    def test_cannot_ask_then_unconfirmed(self):
        payment = make_payment(make_user())
        self.assertEqual(jobs.check_payment(payment.pk, now=aged(payment, 40)), jobs.CANNOT_ASK)
        jobs.check_payment(payment.pk, now=aged(payment, 100))
        payment.refresh_from_db()
        self.assertEqual(payment.status, Status.UNCONFIRMED)


@ALL_FAKE
class SweepTests(TestCase):
    def test_callbacks_switched_off_payments_still_resolve_or_are_flagged(self):
        """Phase 4 done-when."""
        user = make_user()
        start = timezone.now() - timedelta(minutes=5)
        paid = make_payment(user, phone="254700000001", created_at=start)
        failed = make_payment(user, phone="254700000002", created_at=start)
        silent = make_payment(user, phone="254700000003", created_at=start)
        fresh = make_payment(user, phone="254700000004")
        answers = {paid.pk: base.PAID, failed.pk: base.FAILED, silent.pk: base.PENDING}

        with mock.patch.object(FakeProvider, "query", autospec=True,
                               side_effect=lambda self, p: answers.get(p.pk, base.PENDING)):
            counts = jobs.sweep()

        status = dict(Payment.objects.values_list("pk", "status"))
        self.assertEqual(status[paid.pk], Status.PAID)
        self.assertEqual(status[failed.pk], Status.FAILED)
        self.assertEqual(status[silent.pk], Status.UNCONFIRMED)
        self.assertEqual(status[fresh.pk], Status.PENDING)  # too new to ask
        self.assertEqual(counts, {"paid": 1, "failed": 1, "unconfirmed": 1})

        admin = make_admin()
        sign_in(self.client, admin)
        page = self.client.get("/payments/unresolved")
        self.assertContains(page, "Unconfirmed (1)")
        self.assertContains(page, f"/payments/{silent.pk}")

    def test_too_old_to_ask_is_left_unconfirmed_without_asking(self):
        payment = make_payment(make_user(), created_at=timezone.now() - timedelta(hours=25))
        with answer(base.PAID) as query:
            jobs.sweep()
        query.assert_not_called()
        payment.refresh_from_db()
        self.assertEqual(payment.status, Status.UNCONFIRMED)

    def test_callback_that_came_before_its_request_id_is_matched_later(self):
        payment = make_payment(make_user())
        request_id = payment.request_id
        Payment.objects.filter(pk=payment.pk).update(request_id=None, status=Status.INITIATING)
        payment.request_id = request_id
        raw = services.receive_callback(FakeProvider(), "stk",
                                        body=FakeProvider.stk_body(payment, "paid", receipt="QE1"))
        self.assertIsNone(raw.processed_at)

        Payment.objects.filter(pk=payment.pk).update(request_id=request_id, status=Status.PENDING)
        jobs.sweep()
        raw.refresh_from_db()
        payment.refresh_from_db()
        self.assertIsNotNone(raw.processed_at)
        self.assertEqual((payment.status, payment.receipt), (Status.PAID, "QE1"))

    def test_command_prints_a_summary(self):
        make_payment(make_user(), created_at=timezone.now() - timedelta(minutes=5))
        out = StringIO()
        with answer(base.FAILED):
            call_command("sweep", stdout=out)
        self.assertEqual(out.getvalue().strip(), "sweep: failed=1")
        self.assertEqual(RawCallback.objects.count(), 0)


@ALL_FAKE
class CheckNowViewTests(TestCase):
    def test_owner_can_check_now(self):
        user = make_user()
        payment = make_payment(user, created_at=timezone.now() - timedelta(minutes=1))
        sign_in(self.client, user)
        with answer(base.FAILED):
            page = self.client.post(f"/payments/{payment.pk}/check", follow=True)
        self.assertContains(page, "No money was taken")

    def test_other_cashier_cannot(self):
        payment = make_payment(make_user())
        sign_in(self.client, make_user("cashier2"))
        self.assertEqual(self.client.post(f"/payments/{payment.pk}/check").status_code, 404)


@ALL_FAKE
class AdminDecisionTests(TestCase):
    def setUp(self):
        self.cashier = make_user()
        self.admin = make_admin()
        self.payment = make_payment(self.cashier)
        services.mark_unconfirmed(self.payment)
        sign_in(self.client, self.admin)

    def decide(self, **data):
        return self.client.post(f"/payments/{self.payment.pk}/resolve",
                                {"reason": "Checked the KCB statement", **data})

    def test_cashier_cannot_decide(self):
        sign_in(self.client, self.cashier)
        self.assertEqual(self.decide(decision="failed").status_code, 403)

    def test_no_money_arrived(self):
        self.decide(decision="failed")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Status.FAILED)
        log = AuditLog.objects.get(action="payment_resolved_failed")
        self.assertEqual((log.actor, log.after["reason"]), (self.admin, "Checked the KCB statement"))

    def test_money_arrived_needs_a_receipt_and_a_reason(self):
        self.assertContains(self.decide(decision="paid", amount=500), "Enter the receipt",
                            status_code=400)
        response = self.client.post(f"/payments/{self.payment.pk}/resolve",
                                    {"decision": "paid", "receipt": "QZ1", "amount": 500, "reason": ""})
        self.assertEqual(response.status_code, 400)
        self.decide(decision="paid", receipt="qz1", amount=500)
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.receipt), (Status.PAID, "QZ1"))
        # Still reserved for the cashier who sent it.
        self.assertTrue(self.payment.can_be_claimed_by(self.cashier))

    def test_receipt_already_used_is_refused(self):
        make_payment(self.cashier, status=Status.PAID, receipt="QZ1", phone="254700000009")
        self.assertContains(self.decide(decision="paid", receipt="QZ1", amount=500),
                            "already on another payment", status_code=400)

    def test_amount_mismatch_accepted_by_admin_at_the_amount_received(self):
        services.receive_callback(FakeProvider(), "stk",
                                  body=FakeProvider.stk_body(self.payment, "paid", amount=450))
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.flag, Flag.AMOUNT_MISMATCH)
        self.decide(decision="paid", receipt="QM1", amount=450)
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.amount, self.payment.flag),
                         (Status.PAID, 450, ""))
        log = AuditLog.objects.get(action="payment_resolved_paid")
        self.assertEqual(log.before["amount"], 500)

    def test_decision_frees_the_phone_for_a_new_push(self):
        self.decide(decision="failed")
        import uuid
        again = services.start_stk(user=self.cashier, channel="kcb", amount=500,
                                   phone=self.payment.phone, form_token=uuid.uuid4())
        self.assertEqual(again.status, Status.PENDING)

    def test_paid_payment_cannot_be_decided_again(self):
        self.decide(decision="paid", receipt="QZ2", amount=500)
        self.assertContains(self.client.post(f"/payments/{self.payment.pk}/resolve", {"decision": "failed", "reason": "Second look"}, follow=True), "already paid")
