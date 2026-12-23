"""Disputes and the admin's decisions on them. Reassigning or releasing a claim happens only
here: by an admin, with a written reason, logged (money rule 3)."""

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.service import record
from payments import services as payment_services
from payments.models import Payment, Source, Status

from .models import Dispute


class DisputeError(Exception):
    pass


def raise_dispute(*, payment_id, user, reason, request=None):
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if not payment_services.visible_to(user, payment):
            raise DisputeError("Payment not found.")
        if payment.status != Status.PAID or payment.merged_into_id:
            raise DisputeError("Only a paid payment can be disputed.")
        if payment.disputes.filter(status=Dispute.Status.OPEN).exists():
            raise DisputeError("This payment already has an open dispute.")
        try:
            with transaction.atomic():
                dispute = Dispute.objects.create(payment=payment, raised_by=user, reason=reason)
        except IntegrityError:
            raise DisputeError("This payment already has an open dispute.") from None
        record("dispute_raised", actor=user, obj=dispute, request=request,
               after={"payment": payment.pk, "reason": reason})
    return dispute


def involved_admins(dispute):
    """Admins the dispute is about: whoever raised it, sent the push or settled it."""
    payment = dispute.payment
    ids = {dispute.raised_by_id, payment.initiated_by_id, payment.claimed_by_id} - {None}
    User = get_user_model()
    return set(User.objects.filter(pk__in=ids, role=User.Role.ADMIN).values_list("pk", flat=True))


def _other_admins_exist(dispute):
    User = get_user_model()
    return User.objects.filter(role=User.Role.ADMIN, is_active=True).exclude(
        pk__in=involved_admins(dispute)).exists()


def can_decide(dispute, user):
    """Money rule 12: a dispute involving an admin goes to another admin. If no other active
    admin exists, an involved admin may decide it, and the daily report flags that."""
    if not (user.is_admin and user.is_active and dispute.is_open):
        return False
    return user.pk not in involved_admins(dispute) or not _other_admins_exist(dispute)


def eligible_cashiers(payment):
    """Who a payment can be moved to: active users other than its current holder."""
    User = get_user_model()
    current = payment.claimed_by_id if payment.claimed_by_id else payment.initiated_by_id
    return User.objects.filter(is_active=True).exclude(pk=current).order_by("username")


def decide(*, dispute_id, admin, decision, note, new_user=None, request=None):
    with transaction.atomic():
        dispute = Dispute.objects.select_for_update().select_related("payment").get(pk=dispute_id)
        if not dispute.is_open:
            raise DisputeError("This dispute is already decided.")
        if not can_decide(dispute, admin):
            raise DisputeError("Another admin must decide this dispute, because it involves you.")
        self_decided = admin.pk in involved_admins(dispute)
        payment = Payment.objects.select_for_update().get(pk=dispute.payment_id)

        if decision == Dispute.Decision.REASSIGNED:
            _reassign(payment, new_user, admin=admin, note=note, request=request)
        elif decision == Dispute.Decision.RELEASED:
            _release(payment, admin=admin, note=note, request=request)
        elif decision != Dispute.Decision.REJECTED:
            raise DisputeError("Unknown decision.")

        dispute.status = Dispute.Status.RESOLVED
        dispute.decision = decision
        dispute.note = note
        dispute.reassigned_to = new_user if decision == Dispute.Decision.REASSIGNED else None
        dispute.resolved_by = admin
        dispute.resolved_at = timezone.now()
        dispute.self_decided = self_decided
        dispute.save()
        record("dispute_decided", actor=admin, obj=dispute, request=request, after={
            "decision": decision, "note": note, "self_decided": self_decided,
            "reassigned_to": new_user.pk if dispute.reassigned_to else None})
    return dispute


def _reassign(payment, new_user, *, admin, note, request):
    """Settled: the settlement moves to new_user. Not settled yet: the push's reservation
    moves, so new_user can settle it (money rule 3)."""
    if new_user is None or not new_user.is_active:
        raise DisputeError("Choose an active cashier.")
    if payment.claimed_by_id:
        field = "claimed_by"
    elif payment.source == Source.STK:
        field = "initiated_by"
    else:
        raise DisputeError("Nobody holds this payment yet; any cashier can settle it.")
    before = getattr(payment, f"{field}_id")
    if before == new_user.pk:
        raise DisputeError("It is already with that cashier.")
    setattr(payment, field, new_user)
    payment.save(update_fields=[field, "updated_at"])
    payment_services.notify(payment)
    record("payment_reassigned", actor=admin, obj=payment, request=request,
           before={field: before}, after={field: new_user.pk, "reason": note})


def _release(payment, *, admin, note, request):
    """The settlement was wrong; clear it so the payment can be settled again."""
    if not payment.claimed_by_id:
        raise DisputeError("This payment is not settled, so there is nothing to release.")
    before = {"claimed_by": payment.claimed_by_id, "pos_receipt_no": payment.pos_receipt_no,
              "claimed_at": payment.claimed_at.isoformat() if payment.claimed_at else None}
    payment.claimed_by = None
    payment.claimed_at = None
    payment.pos_receipt_no = None
    payment.save(update_fields=["claimed_by", "claimed_at", "pos_receipt_no", "updated_at"])
    payment_services.notify(payment)
    record("payment_claim_released", actor=admin, obj=payment, request=request,
           before=before, after={"reason": note})
