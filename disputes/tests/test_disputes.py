from django.db import transaction
from django.test import TestCase

from accounts.tests.helpers import make_admin, make_user, sign_in
from audit.models import AuditLog
from disputes import services
from disputes.models import Dispute
from payments import services as payment_services
from payments.models import Payment, Source, Status
from payments.tests.helpers import ALL_FAKE, make_payment


def settled(user, claimer=None, **fields):
    payment = make_payment(user, status=Status.PAID, **fields)
    claimer = claimer or user
    assert payment_services.claim(payment_id=payment.pk, user=claimer, pos_receipt_no="POS-1")
    payment.refresh_from_db()
    return payment


@ALL_FAKE
class RaiseTests(TestCase):
    def setUp(self):
        self.cashier = make_user()
        self.other = make_user("cashier2")
        sign_in(self.client, self.cashier)

    def test_cashier_raises_on_own_payment(self):
        payment = settled(self.cashier)
        response = self.client.post(f"/payments/{payment.pk}/dispute",
                                    {"reason": "I settled it for the wrong sale"})
        dispute = Dispute.objects.get()
        self.assertRedirects(response, f"/disputes/{dispute.pk}")
        self.assertEqual((dispute.raised_by, dispute.status), (self.cashier, Dispute.Status.OPEN))
        self.assertTrue(AuditLog.objects.filter(action="dispute_raised").exists())

    def test_not_on_another_cashiers_payment(self):
        payment = settled(self.other)
        response = self.client.post(f"/payments/{payment.pk}/dispute", {"reason": "not mine"})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Dispute.objects.exists())

    def test_only_paid_payments(self):
        payment = make_payment(self.cashier, status=Status.PENDING)
        with self.assertRaises(services.DisputeError):
            services.raise_dispute(payment_id=payment.pk, user=self.cashier, reason="still waiting")

    def test_one_open_dispute_per_payment(self):
        payment = settled(self.cashier)
        services.raise_dispute(payment_id=payment.pk, user=self.cashier, reason="first one")
        with self.assertRaises(services.DisputeError):
            services.raise_dispute(payment_id=payment.pk, user=self.cashier, reason="second one")

    def test_reason_required(self):
        payment = settled(self.cashier)
        self.client.post(f"/payments/{payment.pk}/dispute", {"reason": ""})
        self.assertFalse(Dispute.objects.exists())

    def test_cashier_sees_only_own_disputes(self):
        mine = services.raise_dispute(payment_id=settled(self.cashier).pk, user=self.cashier,
                                      reason="mine here")
        theirs = services.raise_dispute(payment_id=settled(self.other, phone="254700000002").pk,
                                        user=self.other, reason="theirs here")
        self.assertEqual(self.client.get(f"/disputes/{theirs.pk}").status_code, 404)
        page = self.client.get("/disputes")
        self.assertEqual(list(page.context["open"]), [mine])

    def test_never_deleted(self):
        services.raise_dispute(payment_id=settled(self.cashier).pk, user=self.cashier,
                               reason="keep this one")
        with self.assertRaises(Exception), transaction.atomic():
            Dispute.objects.all().delete()
        self.assertEqual(Dispute.objects.count(), 1)


@ALL_FAKE
class DecideTests(TestCase):
    def setUp(self):
        self.admin = make_admin()
        self.cashier = make_user()
        self.right = make_user("cashier2")

    def dispute(self, payment, by=None):
        return services.raise_dispute(payment_id=payment.pk, user=by or self.cashier,
                                      reason="wrong cashier settled it")

    def decide(self, dispute, decision, new_user=None, admin=None):
        return services.decide(dispute_id=dispute.pk, admin=admin or self.admin, decision=decision,
                               note="checked the POS", new_user=new_user)

    def test_move_a_settlement_to_another_cashier(self):
        payment = settled(self.cashier)
        dispute = self.decide(self.dispute(payment), Dispute.Decision.REASSIGNED, self.right)
        payment.refresh_from_db()
        self.assertEqual(payment.claimed_by, self.right)
        self.assertEqual((dispute.status, dispute.reassigned_to, dispute.self_decided),
                         (Dispute.Status.RESOLVED, self.right, False))
        log = AuditLog.objects.get(action="payment_reassigned")
        self.assertEqual(log.before, {"claimed_by": self.cashier.pk})

    def test_move_an_unsettled_push_reservation(self):
        payment = make_payment(self.cashier, status=Status.PAID)
        self.decide(self.dispute(payment), Dispute.Decision.REASSIGNED, self.right)
        self.assertFalse(payment_services.claim(payment_id=payment.pk, user=self.cashier))
        self.assertTrue(payment_services.claim(payment_id=payment.pk, user=self.right))

    def test_unsettled_manual_payment_cannot_be_moved(self):
        payment = make_payment(None, source=Source.MANUAL, status=Status.PAID, phone="")
        with self.assertRaises(services.DisputeError):
            self.decide(self.dispute(payment), Dispute.Decision.REASSIGNED, self.right)
        self.assertTrue(Dispute.objects.get().is_open)

    def test_release_lets_it_be_settled_again(self):
        payment = settled(self.cashier)
        self.decide(self.dispute(payment), Dispute.Decision.RELEASED)
        payment.refresh_from_db()
        self.assertEqual((payment.claimed_by, payment.claimed_at, payment.pos_receipt_no),
                         (None, None, None))
        self.assertEqual(payment.status, Status.PAID)
        self.assertTrue(payment_services.claim(payment_id=payment.pk, user=self.cashier,
                                               pos_receipt_no="POS-2"))

    def test_reject_changes_nothing(self):
        payment = settled(self.cashier)
        self.decide(self.dispute(payment), Dispute.Decision.REJECTED)
        after = Payment.objects.get(pk=payment.pk)
        self.assertEqual((after.claimed_by, after.pos_receipt_no), (self.cashier, "POS-1"))

    def test_decided_only_once(self):
        dispute = self.dispute(settled(self.cashier))
        self.decide(dispute, Dispute.Decision.REJECTED)
        with self.assertRaises(services.DisputeError):
            self.decide(dispute, Dispute.Decision.RELEASED)

    def test_cashier_cannot_decide(self):
        dispute = self.dispute(settled(self.cashier))
        sign_in(self.client, self.cashier)
        response = self.client.post(f"/disputes/{dispute.pk}/resolve",
                                    {"decision": "released", "note": "letting myself off"})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Dispute.objects.get().is_open)

    def test_admin_decides_through_the_page(self):
        payment = settled(self.cashier)
        dispute = self.dispute(payment)
        sign_in(self.client, self.admin)
        self.assertContains(self.client.get(f"/disputes/{dispute.pk}"), "Save decision")
        self.client.post(f"/disputes/{dispute.pk}/resolve", {
            "decision": "reassigned", "new_user": self.right.pk, "note": "POS shows cashier2"})
        payment.refresh_from_db()
        self.assertEqual(payment.claimed_by, self.right)

    def test_move_needs_a_cashier_and_a_reason(self):
        dispute = self.dispute(settled(self.cashier))
        sign_in(self.client, self.admin)
        response = self.client.post(f"/disputes/{dispute.pk}/resolve",
                                    {"decision": "reassigned", "note": ""})
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Dispute.objects.get().is_open)


@ALL_FAKE
class AdminInvolvedTests(TestCase):
    """Money rule 12."""

    def setUp(self):
        self.admin = make_admin()
        self.cashier = make_user()

    def test_single_admin_decides_own_dispute_and_it_is_flagged(self):
        payment = settled(self.admin)
        dispute = services.raise_dispute(payment_id=payment.pk, user=self.admin, reason="my mistake")
        self.assertTrue(services.can_decide(dispute, self.admin))
        dispute = services.decide(dispute_id=dispute.pk, admin=self.admin,
                                  decision=Dispute.Decision.RELEASED, note="wrong sale")
        self.assertTrue(dispute.self_decided)

    def test_with_a_second_admin_the_involved_admin_cannot_decide(self):
        second = make_admin("admin2")
        payment = settled(self.admin)
        dispute = services.raise_dispute(payment_id=payment.pk, user=self.admin,
                                         reason="my mistake")
        self.assertFalse(services.can_decide(dispute, self.admin))
        with self.assertRaises(services.DisputeError):
            services.decide(dispute_id=dispute.pk, admin=self.admin,
                            decision=Dispute.Decision.REJECTED, note="fine really")
        dispute = services.decide(dispute_id=dispute.pk, admin=second,
                                  decision=Dispute.Decision.REJECTED, note="checked it")
        self.assertFalse(dispute.self_decided)

    def test_admin_who_settled_is_involved_even_if_a_cashier_raised_it(self):
        second = make_admin("admin2")
        payment = make_payment(None, source=Source.MANUAL, status=Status.PAID, phone="")
        payment_services.claim(payment_id=payment.pk, user=self.admin)
        dispute = services.raise_dispute(payment_id=payment.pk, user=self.cashier,
                                         reason="admin settled my customer")
        self.assertFalse(services.can_decide(dispute, self.admin))
        self.assertTrue(services.can_decide(dispute, second))

    def test_disabled_second_admin_does_not_count(self):
        make_admin("admin2", is_active=False)
        payment = settled(self.admin)
        dispute = services.raise_dispute(payment_id=payment.pk, user=self.admin, reason="my mistake")
        self.assertTrue(services.can_decide(dispute, self.admin))

    def test_page_tells_the_involved_admin_to_wait(self):
        make_admin("admin2")
        payment = settled(self.admin)
        dispute = services.raise_dispute(payment_id=payment.pk, user=self.admin, reason="my mistake")
        sign_in(self.client, self.admin)
        page = self.client.get(f"/disputes/{dispute.pk}")
        self.assertContains(page, "another admin must decide")
        self.assertNotContains(page, "Save decision")
