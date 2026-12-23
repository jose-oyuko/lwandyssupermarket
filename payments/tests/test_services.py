import uuid
from unittest import mock

from django.db import DatabaseError, IntegrityError, transaction
from django.test import TestCase

from accounts.tests.helpers import make_admin, make_user
from payments import phones, services
from payments.models import Flag, Payment, RawCallback, Status
from payments.providers import base
from payments.providers.fake import FakeProvider

from .helpers import ALL_FAKE, PHONE, make_payment


def callback(payment, outcome, **kwargs):
    return services.receive_callback(FakeProvider(), "stk",
                                     body=FakeProvider.stk_body(payment, outcome, **kwargs))


class PhoneTests(TestCase):
    def test_normalize(self):
        for raw in ["0712345678", "0712 345 678", "712345678", "254712345678", "+254 712 345 678"]:
            self.assertEqual(phones.normalize(raw), "254712345678", raw)
        self.assertEqual(phones.normalize("0112345678"), "254112345678")
        for bad in ["", "12345", "0812345678", "25481234567", "07123456789"]:
            self.assertIsNone(phones.normalize(bad), bad)

    def test_mask_hides_the_middle(self):
        self.assertEqual(phones.mask("254712345678"), "07*****678")


@ALL_FAKE
class StartStkTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def start(self, token=None, phone=PHONE, amount=500, user=None):
        return services.start_stk(user=user or self.user, channel="kcb", amount=amount,
                                  phone=phone, form_token=token or uuid.uuid4())

    def test_accepted_push_is_pending(self):
        payment = self.start()
        self.assertEqual(payment.status, Status.PENDING)
        self.assertTrue(payment.request_id.startswith("fake-"))

    def test_double_tap_sends_one_push(self):
        token = uuid.uuid4()
        with mock.patch.object(FakeProvider, "initiate", autospec=True,
                               side_effect=FakeProvider.initiate) as initiate:
            first = self.start(token)
            second = self.start(token)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(initiate.call_count, 1)
        self.assertEqual(Payment.objects.count(), 1)

    def test_same_form_token_by_another_user_is_refused(self):
        token = uuid.uuid4()
        self.start(token)
        with self.assertRaises(Exception):
            self.start(token, user=make_user("cashier2"))

    def test_timeout_is_unconfirmed_and_never_retried(self):
        with mock.patch.object(FakeProvider, "initiate", side_effect=TimeoutError) as initiate:
            payment = self.start()
        self.assertEqual(payment.status, Status.UNCONFIRMED)
        self.assertEqual(initiate.call_count, 1)

    def test_rejected_push_fails(self):
        with mock.patch.object(FakeProvider, "initiate",
                               return_value=base.InitiateResult(base.REJECTED, result_code="x1")):
            payment = self.start()
        self.assertEqual((payment.status, payment.result_code), (Status.FAILED, "x1"))

    def test_new_push_blocked_while_one_is_unresolved_for_the_phone(self):
        first = self.start()
        with self.assertRaises(services.PhoneBusy) as busy:
            self.start(user=make_user("cashier2"))
        self.assertEqual(busy.exception.payment.pk, first.pk)
        services.mark_unconfirmed(first)
        with self.assertRaises(services.PhoneBusy):
            self.start()
        self.assertEqual(self.start(phone="254798765432").status, Status.PENDING)

    def test_database_blocks_a_second_open_push_even_without_the_check(self):
        make_payment(self.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_payment(self.user)

    def test_phone_is_free_again_once_resolved(self):
        first = self.start()
        callback(first, "failed")
        self.assertEqual(self.start().status, Status.PENDING)

    def test_disabled_channel_is_refused(self):
        with self.settings(FAKE_CHANNELS=["kcb"]), self.assertRaises(LookupError):
            services.start_stk(user=self.user, channel="mpesa_till", amount=5, phone=PHONE,
                               form_token=uuid.uuid4())
        self.assertFalse(Payment.objects.exists())


@ALL_FAKE
class CallbackTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.payment = make_payment(self.user)

    def test_paid(self):
        raw = callback(self.payment, "paid", receipt="QAB123")
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.receipt), (Status.PAID, "QAB123"))
        self.assertIsNotNone(self.payment.paid_at)
        self.assertIsNotNone(raw.processed_at)

    def test_duplicate_callback_changes_nothing(self):
        callback(self.payment, "paid", receipt="QAB123")
        self.payment.refresh_from_db()
        updated = self.payment.updated_at
        raw = callback(self.payment, "paid", receipt="QAB123")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.updated_at, updated)
        self.assertEqual(raw.error, "duplicate")
        self.assertEqual(RawCallback.objects.count(), 2)

    def test_failure_after_paid_is_ignored(self):
        callback(self.payment, "paid", receipt="QAB123")
        callback(self.payment, "failed")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Status.PAID)

    def test_late_paid_callback_after_unconfirmed(self):
        services.mark_unconfirmed(self.payment)
        callback(self.payment, "paid", receipt="QAB123")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Status.PAID)

    def test_late_paid_callback_after_failed_needs_a_receipt(self):
        callback(self.payment, "failed")
        callback(self.payment, "paid", receipt="")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Status.FAILED)
        self.assertEqual(self.payment.flag, Flag.PAID_WITHOUT_RECEIPT)
        callback(self.payment, "paid", receipt="QAB999")
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.receipt), (Status.PAID, "QAB999"))

    def test_amount_mismatch_is_never_accepted(self):
        callback(self.payment, "paid", receipt="QAB123", amount=self.payment.amount - 1)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Status.UNCONFIRMED)
        self.assertEqual(self.payment.flag, Flag.AMOUNT_MISMATCH)
        self.assertEqual(self.payment.reported_amount, 499)
        self.assertIsNone(self.payment.receipt)

    def test_receipt_already_used_elsewhere_is_flagged(self):
        make_payment(make_user("cashier2"), status=Status.PAID, receipt="QAB123",
                     phone="254700000001")
        callback(self.payment, "paid", receipt="QAB123")
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.flag),
                         (Status.UNCONFIRMED, Flag.RECEIPT_CONFLICT))

    def test_unknown_request_is_kept_for_later(self):
        self.payment.request_id = "fake-not-ours"
        raw = callback(self.payment, "paid")
        self.assertIsNone(raw.processed_at)
        self.assertIn("No payment with request id", raw.error)

    def test_raw_body_is_saved_even_when_it_cannot_be_read(self):
        raw = services.receive_callback(FakeProvider(), "stk", body=b"not json")
        self.assertEqual(bytes(raw.body), b"not json")
        self.assertIn("JSONDecodeError", raw.error)

    def test_payments_and_callbacks_are_never_deleted(self):
        raw = callback(self.payment, "failed")
        with self.assertRaises(PermissionError):
            self.payment.delete()
        with self.assertRaises(DatabaseError), transaction.atomic():
            Payment.objects.filter(pk=self.payment.pk).delete()
        with self.assertRaises(DatabaseError), transaction.atomic():
            RawCallback.objects.filter(pk=raw.pk).delete()


class ClaimTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_only_a_paid_payment_can_be_claimed(self):
        for status in [Status.PENDING, Status.UNCONFIRMED, Status.FAILED]:
            payment = make_payment(self.user, status=status, phone=f"2547000000{len(status):02d}")
            self.assertFalse(services.claim(payment_id=payment.pk, user=self.user), status)

    def test_claim_once(self):
        payment = make_payment(self.user, status=Status.PAID)
        self.assertTrue(services.claim(payment_id=payment.pk, user=self.user, pos_receipt_no="A12"))
        self.assertFalse(services.claim(payment_id=payment.pk, user=self.user))
        payment.refresh_from_db()
        self.assertEqual((payment.claimed_by, payment.pos_receipt_no), (self.user, "A12"))

    def test_stk_payment_is_reserved_for_its_initiator_even_against_admins(self):
        payment = make_payment(self.user, status=Status.PAID)
        self.assertFalse(services.claim(payment_id=payment.pk, user=make_user("cashier2")))
        self.assertFalse(services.claim(payment_id=payment.pk, user=make_admin()))

    def test_manual_payment_can_be_claimed_by_anyone_once(self):
        payment = make_payment(None, status=Status.PAID, source="manual")
        other = make_user("cashier2")
        self.assertTrue(services.claim(payment_id=payment.pk, user=other))
        self.assertFalse(services.claim(payment_id=payment.pk, user=self.user))

    def test_database_refuses_a_claim_on_an_unpaid_payment(self):
        payment = make_payment(self.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Payment.objects.filter(pk=payment.pk).update(claimed_by=self.user)
