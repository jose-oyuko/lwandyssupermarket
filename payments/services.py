"""Everything that changes a payment goes through here. The money rules (AGENTS.md section 6)
are enforced in this module and by the database constraints on Payment."""

import json
import logging
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.db.models.functions import Now
from django.utils import timezone

from audit.service import record

from . import channels, phones
from .models import CLAIM_BLOCKING_FLAGS, TRANSITIONS, Flag, Payment, RawCallback, Source, Status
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
    if payment.source == Source.STK and to in (Status.PAID, Status.FAILED):
        release_holds(payment.channel, payment.amount)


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
            other = None
            if result.receipt:
                other = (Payment.objects.select_for_update()
                         .filter(receipt=result.receipt).exclude(pk=payment.pk).first())
            if payment.status == Status.PAID:
                if payment.receipt == result.receipt:
                    return payment, "duplicate"
                if payment.receipt is None and result.receipt and result.amount == payment.amount:
                    # Marked paid by a status query, which gives no receipt; now we have it.
                    if other is None:
                        payment.receipt = result.receipt
                        payment.save(update_fields=["receipt", "updated_at"])
                        record("payment_receipt_added", obj=payment, after={"receipt": result.receipt})
                        release_holds(payment.channel, payment.amount)
                        return payment, "receipt added"
                    if mergeable(other, payment):
                        merge(other, payment)
                        return payment, f"merged manual payment {other.pk}"
                return payment, f"already paid with another receipt; ignored {result.receipt}"
            if result.amount != payment.amount:
                _flag(payment, Flag.AMOUNT_MISMATCH, reported_amount=result.amount)
            elif not result.receipt:
                _flag(payment, Flag.PAID_WITHOUT_RECEIPT)
            elif other is not None and mergeable(other, payment):
                # The customer's payment notice came first (7.5): same money, one payment.
                merge(other, payment, result_code=result.result_code)
                return payment, f"merged manual payment {other.pk}"
            elif other is not None:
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


NOTICE_KINDS = ("c2b", "pull", "notice")


def _apply_raw(raw, provider):
    body = bytes(raw.body)
    if raw.kind == "stk":
        return apply_stk_result(provider.parse_stk_callback(body), provider.name)
    if raw.kind == "pull":
        return apply_notice(provider.parse_pull_item(body, raw.headers.get("pull_channel", "")))
    if raw.kind in NOTICE_KINDS:
        return apply_notice(provider.parse_payment_notice(body))
    raise ValueError(f"Unsupported callback kind {raw.kind!r}")


def process_raw(raw, provider):
    try:
        try:
            payment, note = _apply_raw(raw, provider)
        except IntegrityError:
            # A push result and its payment notice raced for the same receipt. The loser
            # tries once more and now sees the winner's row.
            payment, note = _apply_raw(raw, provider)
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


# --- Manual payments (7.5) -------------------------------------------------------------


def push_candidates(channel, amount, *, before):
    """Pushes that could be the same money as a manual payment received at `before`:
    same channel and amount, sent earlier, and not yet settled with a receipt."""
    return Payment.objects.filter(
        source=Source.STK, channel=channel, amount=amount, merged_into__isnull=True,
        created_at__lte=before,
        created_at__gte=before - timedelta(hours=settings.SMPAY_QUERY_WINDOW_HOURS),
    ).filter(Q(status__in=OPEN_FOR_CHECK) | Q(status=Status.PAID, receipt__isnull=True))


def apply_notice(notice):
    """A payment notice (C2B confirmation, Pull Transactions, later KCB IPN). Merged by receipt,
    so each payment appears once however many times and in whatever order it is reported.
    Returns (payment, note)."""
    if not notice.channel:
        raise ValueError("Notice for a shortcode that is not one of our channels")
    if not notice.receipt:
        raise ValueError("Notice without a receipt")
    with transaction.atomic():
        existing = Payment.objects.select_for_update().filter(receipt=notice.receipt).first()
        if existing is not None:
            if existing.amount != notice.amount or existing.channel != notice.channel:
                # Money rule 9: never auto-accepted. Left in the admin's unmatched list.
                raise ValueError(f"Receipt {notice.receipt} is on payment {existing.pk} with a "
                                 f"different amount or channel")
            return existing, "duplicate"
        now = timezone.now()
        held = push_candidates(notice.channel, notice.amount, before=now).exists()
        payment = Payment.objects.create(
            channel=notice.channel, source=Source.MANUAL, amount=notice.amount,
            phone=(notice.phone or "")[:20], status=Status.PAID, receipt=notice.receipt,
            paid_at=notice.paid_at or now, result_code="notice", created_at=now,
            flag=Flag.HELD if held else "")
        notify(payment)
        record("manual_payment_received", obj=payment, after={
            "channel": payment.channel, "amount": payment.amount, "receipt": payment.receipt,
            "phone": phones.mask(payment.phone), "held": held})
    return payment, "held: a push may be the same payment" if held else ""


def mergeable(manual, push):
    """True when `manual` can be folded into `push`: same money, nobody settled it yet."""
    return (manual.source == Source.MANUAL and push.source == Source.STK
            and manual.status == Status.PAID and manual.claimed_by_id is None
            and manual.merged_into_id is None and manual.channel == push.channel
            and manual.amount == push.amount)


def merge(manual, push, *, actor=None, request=None, reason="", result_code=""):
    """The manual notice and the push are the same money. The push keeps the receipt and
    stays reserved for its cashier; the notice row is kept, marked merged, never claimable.
    The caller holds both row locks."""
    receipt = manual.receipt
    manual.receipt, manual.flag, manual.merged_into = None, Flag.MERGED, push
    manual.save(update_fields=["receipt", "flag", "merged_into", "updated_at"])  # frees the receipt
    notify(manual)
    record("manual_payment_merged", actor=actor, obj=manual, request=request,
           before={"receipt": receipt}, after={"merged_into": push.pk, "reason": reason})
    if push.status == Status.PAID:
        push.receipt = receipt
        push.save(update_fields=["receipt", "updated_at"])
        notify(push)
        record("payment_receipt_added", actor=actor, obj=push, request=request,
               after={"receipt": receipt, "from_payment": manual.pk})
        release_holds(push.channel, push.amount)
    else:
        move(push, Status.PAID, actor=actor, request=request, flag="", receipt=receipt,
             paid_at=manual.paid_at or timezone.now(),
             result_code=result_code or "merged_notice")


def release_holds(channel=None, amount=None):
    """Free held manual payments that no push can explain any more. Returns how many."""
    held = Payment.objects.select_for_update().filter(source=Source.MANUAL, flag=Flag.HELD)
    if channel is not None:
        held = held.filter(channel=channel, amount=amount)
    released = 0
    with transaction.atomic():
        for manual in held:
            if not push_candidates(manual.channel, manual.amount, before=manual.created_at).exists():
                manual.flag = ""
                manual.save(update_fields=["flag", "updated_at"])
                notify(manual)
                record("manual_hold_released", obj=manual, after={"why": "no push can explain it"})
                released += 1
    return released


def release_hold(*, payment_id, admin, reason, request=None):
    """Admin decides a held manual payment is separate money; anyone may then claim it."""
    with transaction.atomic():
        manual = Payment.objects.select_for_update().get(pk=payment_id)
        if manual.flag != Flag.HELD:
            raise ResolveError("This payment is not held.")
        manual.flag = ""
        manual.save(update_fields=["flag", "updated_at"])
        notify(manual)
        record("manual_hold_released", actor=admin, obj=manual, request=request,
               after={"why": "admin", "reason": reason})
    return manual


MERGE_INTO_STATUSES = [Status.PENDING, Status.UNCONFIRMED, Status.FAILED, Status.PAID]


def merge_by_admin(*, manual_id, push_id, admin, reason, request=None):
    """Admin decides a held manual payment is the money for a push (e.g. the push was marked
    paid by a status query, which gives no receipt)."""
    with transaction.atomic():
        rows = {p.pk: p for p in Payment.objects.select_for_update()
                .filter(pk__in=[manual_id, push_id]).order_by("pk")}
        manual, push = rows.get(manual_id), rows.get(push_id)
        if manual is None or push is None or manual_id == push_id:
            raise ResolveError("Payment not found.")
        if manual.flag != Flag.HELD or not mergeable(manual, push):
            raise ResolveError("These two payments cannot be merged.")
        if push.status not in MERGE_INTO_STATUSES or (push.status == Status.PAID and push.receipt):
            raise ResolveError("That push already has its own receipt.")
        merge(manual, push, actor=admin, request=request, reason=reason, result_code="admin_merged")
    return push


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
            .exclude(flag__in=CLAIM_BLOCKING_FLAGS)  # 7.5: held until an admin or a push decides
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
