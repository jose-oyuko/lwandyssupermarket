"""Everything that changes a payment goes through here. The money rules (AGENTS.md section 6)
are enforced in this module and by the database constraints on Payment."""

import json
import logging

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.db.models.functions import Now
from django.utils import timezone

from audit.service import record

from . import channels, phones
from .models import TRANSITIONS, Flag, Payment, RawCallback, Source, Status
from .providers import base

log = logging.getLogger(__name__)

NOTIFY_CHANNEL = "smpay_payment"
OPEN_FOR_CHECK = [Status.INITIATING, Status.PENDING, Status.UNCONFIRMED]


class PhoneBusy(Exception):
    """Money rule 6: a push to this phone is still unresolved."""

    def __init__(self, payment):
        super().__init__("A payment to this phone is still unresolved.")
        self.payment = payment


class UnknownRequest(Exception):
    pass


def notify(payment):
    """Announce a change. Postgres delivers NOTIFY only when the transaction commits,
    so listeners never hear about a change that was rolled back (section 10.1)."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_notify(%s, %s)",
                       [NOTIFY_CHANNEL, json.dumps({"id": payment.pk, "status": payment.status})])


def move(payment, to, *, actor=None, request=None, **fields):
    """Change status. The caller holds the row lock (select_for_update) inside a transaction."""
    if to not in TRANSITIONS[payment.status]:
        raise ValueError(f"Payment {payment.pk}: {payment.status} -> {to} is not allowed.")
    if payment.status == Status.FAILED and to == Status.PAID and not fields.get("receipt"):
        raise ValueError("FAILED -> PAID needs a receipt.")
    before = payment.status
    payment.status = to
    for name, value in fields.items():
        setattr(payment, name, value)
    payment.save(update_fields=["status", "updated_at", *fields])
    notify(payment)
    record("payment_status", actor=actor, obj=payment, request=request,
           before={"status": before}, after={"status": to, **_public(fields)})


def _flag(payment, flag, **fields):
    """Something needs an admin. Never auto-accepted (money rule 9)."""
    if payment.flag == flag and all(getattr(payment, k) == v for k, v in fields.items()):
        return
    payment.flag = flag
    for name, value in fields.items():
        setattr(payment, name, value)
    if payment.status in (Status.INITIATING, Status.PENDING):
        move(payment, Status.UNCONFIRMED, flag=flag, **fields)
    else:
        payment.save(update_fields=["flag", "updated_at", *fields])
        notify(payment)
    record("payment_flagged", obj=payment, after={"flag": flag, **_public(fields)})


def _public(fields):
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in fields.items()}


# --- STK push -------------------------------------------------------------------------


def start_stk(*, user, channel, amount, phone, form_token, pos_receipt_no=None, request=None):
    """Save the payment, then send the push exactly once (money rule 5).
    A second submit of the same form returns the first payment (double tap on Send)."""
    existing = Payment.objects.filter(form_token=form_token).first()
    if existing is not None:
        return _same_form(existing, user)
    busy = _open_push(phone)
    if busy is not None:
        raise PhoneBusy(busy)
    provider = channels.get_provider(channel)

    try:
        with transaction.atomic():
            payment = Payment.objects.create(
                channel=channel, source=Source.STK, amount=amount, phone=phone,
                status=Status.INITIATING, initiated_by=user, form_token=form_token,
                pos_receipt_no=pos_receipt_no or None,
            )
            record("stk_requested", actor=user, obj=payment, request=request, after={
                "channel": channel, "amount": amount, "phone": phones.mask(phone)})
    except IntegrityError:
        existing = Payment.objects.filter(form_token=form_token).first()
        if existing is not None:
            return _same_form(existing, user)
        busy = _open_push(phone)
        if busy is not None:
            raise PhoneBusy(busy) from None
        raise

    try:
        result = provider.initiate(payment)
    except Exception:  # money rule 4: an error is never a failure
        log.exception("STK initiate failed for payment %s", payment.pk)
        result = base.InitiateResult(base.UNKNOWN)

    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.status == Status.INITIATING:
            if result.outcome == base.ACCEPTED and result.request_id:
                move(payment, Status.PENDING, request_id=result.request_id)
            elif result.outcome == base.REJECTED:
                move(payment, Status.FAILED, result_code=result.result_code)
            else:
                move(payment, Status.UNCONFIRMED, result_code=result.result_code)
    return payment


def _same_form(payment, user):
    if payment.initiated_by_id != user.pk:
        raise PermissionDenied
    return payment


def _open_push(phone):
    return Payment.objects.filter(source=Source.STK, phone=phone, status__in=[
        Status.INITIATING, Status.PENDING, Status.UNCONFIRMED]).first()


def apply_stk_result(result, provider_name):
    """Apply a provider's STK answer. Returns (payment, note). Safe to repeat (money rule 7)."""
    with transaction.atomic():
        payment = (Payment.objects.select_for_update()
                   .filter(request_id=result.request_id,
                           channel__in=channels.provider_channels(provider_name))
                   .first())
        if payment is None:
            raise UnknownRequest(result.request_id)

        if result.outcome == base.PAID:
            if payment.status == Status.PAID:
                if payment.receipt == result.receipt:
                    return payment, "duplicate"
                if (payment.receipt is None and result.receipt and result.amount == payment.amount
                        and not Payment.objects.filter(receipt=result.receipt).exists()):
                    # Marked paid by a status query, which gives no receipt; now we have it.
                    payment.receipt = result.receipt
                    payment.save(update_fields=["receipt", "updated_at"])
                    record("payment_receipt_added", obj=payment, after={"receipt": result.receipt})
                    return payment, "receipt added"
                return payment, f"already paid with another receipt; ignored {result.receipt}"
            if result.amount != payment.amount:
                _flag(payment, Flag.AMOUNT_MISMATCH, reported_amount=result.amount)
            elif not result.receipt:
                _flag(payment, Flag.PAID_WITHOUT_RECEIPT)
            elif Payment.objects.filter(receipt=result.receipt).exclude(pk=payment.pk).exists():
                _flag(payment, Flag.RECEIPT_CONFLICT)
            else:
                move(payment, Status.PAID, receipt=result.receipt, paid_at=timezone.now(),
                      result_code=result.result_code)
            return payment, ""

        if result.outcome == base.FAILED:
            if payment.status in (Status.INITIATING, Status.PENDING, Status.UNCONFIRMED):
                move(payment, Status.FAILED, result_code=result.result_code)
                return payment, ""
            return payment, f"failure ignored, payment already {payment.status}"

        raise ValueError(f"Unknown STK outcome {result.outcome!r}")


UNKNOWN_REQUEST_ERROR = "No payment with request id"


def receive_callback(provider, kind, *, body, headers=None, source_ip=None):
    """Save the raw callback first (money rule 8), then process it."""
    raw = RawCallback.objects.create(provider=provider.name, kind=kind, headers=headers or {},
                                     body=body, source_ip=source_ip)
    return process_raw(raw, provider)


def process_raw(raw, provider):
    try:
        if raw.kind != "stk":
            raise ValueError(f"Unsupported callback kind {raw.kind!r}")
        payment, note = apply_stk_result(provider.parse_stk_callback(bytes(raw.body)), provider.name)
        raw.payment, raw.error, raw.processed_at = payment, note, timezone.now()
    except UnknownRequest as error:
        # Can arrive before the initiate answer is saved; the sweep retries it.
        raw.error = f"{UNKNOWN_REQUEST_ERROR} {error}"
    except Exception as error:
        log.exception("Callback %s could not be processed", raw.pk)
        raw.error = f"{type(error).__name__}: {error}"
    raw.save(update_fields=["payment", "error", "processed_at"])
    return raw


def mark_unconfirmed(payment, *, actor=None, reason="no_answer"):
    """No clear answer from the provider (money rule 4)."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.status in (Status.INITIATING, Status.PENDING):
            move(payment, Status.UNCONFIRMED, actor=actor, result_code=reason)
    return payment


# --- Admin decisions ------------------------------------------------------------------


class ResolveError(Exception):
    pass


def resolve_failed(*, payment_id, admin, reason, request=None):
    """Admin decides no money arrived (e.g. after checking the statement)."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.status not in OPEN_FOR_CHECK:
            raise ResolveError(f"Payment is already {payment.get_status_display().lower()}.")
        flag = payment.flag
        move(payment, Status.FAILED, actor=admin, request=request, flag="",
             result_code="admin_failed")
        record("payment_resolved_failed", actor=admin, obj=payment, request=request,
               before={"flag": flag}, after={"reason": reason})
    return payment


def resolve_paid(*, payment_id, admin, receipt, amount, reason, request=None):
    """Admin confirms the money arrived, with the provider's receipt as proof."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.status not in (*OPEN_FOR_CHECK, Status.FAILED):
            raise ResolveError(f"Payment is already {payment.get_status_display().lower()}.")
        if Payment.objects.filter(receipt=receipt).exclude(pk=payment.pk).exists():
            raise ResolveError("That receipt is already on another payment.")
        before = {"flag": payment.flag, "amount": payment.amount}
        move(payment, Status.PAID, actor=admin, request=request, flag="", receipt=receipt,
             amount=amount, paid_at=timezone.now(), result_code="admin_paid")
        record("payment_resolved_paid", actor=admin, obj=payment, request=request,
               before=before, after={"amount": amount, "receipt": receipt, "reason": reason})
    return payment


# --- Claim ----------------------------------------------------------------------------


def claim(*, payment_id, user, pos_receipt_no=None, request=None):
    """Money rules 1-3: one conditional UPDATE; zero rows means refuse."""
    with transaction.atomic():
        updated = (
            Payment.objects.filter(pk=payment_id, status=Status.PAID, claimed_by__isnull=True)
            .filter(Q(initiated_by__isnull=True) | Q(initiated_by=user))
            .update(claimed_by=user, claimed_at=Now(), pos_receipt_no=pos_receipt_no or None,
                    updated_at=Now())
        )
        if updated:
            payment = Payment.objects.get(pk=payment_id)
            notify(payment)
            record("payment_claimed", actor=user, obj=payment, request=request,
                   after={"pos_receipt_no": payment.pos_receipt_no})
    return bool(updated)


def visible_to(user, payment):
    """Money rule 11: who may see a payment."""
    return (user.is_admin or payment.initiated_by_id == user.pk
            or payment.claimed_by_id == user.pk
            or (payment.initiated_by_id is None and payment.source == Source.MANUAL))
