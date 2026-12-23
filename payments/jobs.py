"""Missing and late callbacks (AGENTS.md phase 4).

A push normally ends with a callback. When none comes, ask the provider (where it can be
asked) and, failing that, mark the payment UNCONFIRMED so an admin sees it. Never re-send a
push (money rule 5) and never treat silence as a failure (money rule 4)."""

import json
import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import channels, services
from .models import Payment, RawCallback, Source, Status
from .providers import base

log = logging.getLogger(__name__)

# What check_payment did, for the sweep summary and the "Check now" message.
RESOLVED_PAID, RESOLVED_FAILED = "paid", "failed"
NOW_UNCONFIRMED, STILL_WAITING, CANNOT_ASK, SKIPPED = "unconfirmed", "waiting", "cannot_ask", "skipped"


def check_payment(payment_id, *, actor=None, now=None):
    """Ask the provider about one open payment and apply a clear answer."""
    now = now or timezone.now()
    payment = Payment.objects.get(pk=payment_id)
    if payment.flag or payment.status not in services.OPEN_FOR_CHECK:
        return SKIPPED
    age = (now - payment.created_at).total_seconds()

    if payment.status == Status.INITIATING:
        # The process died between saving and hearing back. Do not send again.
        if age >= settings.SMPAY_INITIATING_TIMEOUT_SECONDS:
            services.mark_unconfirmed(payment, actor=actor, reason="initiate_interrupted")
            return NOW_UNCONFIRMED
        return STILL_WAITING

    provider = channels.provider_for_existing(payment.channel)
    outcome = base.UNSUPPORTED
    if provider is not None and payment.request_id:
        try:
            outcome = provider.query(payment)
        except Exception:  # a failed question is not an answer
            log.exception("Status query failed for payment %s", payment.pk)
            outcome = base.PENDING

    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.flag or payment.status not in (Status.PENDING, Status.UNCONFIRMED):
            return SKIPPED  # a callback or an admin got there first
        if outcome == base.PAID:
            services.move(payment, Status.PAID, actor=actor, paid_at=now, result_code="query_paid")
            return RESOLVED_PAID
        if outcome == base.FAILED:
            services.move(payment, Status.FAILED, actor=actor, result_code="query_failed")
            return RESOLVED_FAILED
        if payment.status == Status.PENDING and age >= settings.SMPAY_PENDING_TIMEOUT_SECONDS:
            services.move(payment, Status.UNCONFIRMED, actor=actor, result_code="no_answer")
            return NOW_UNCONFIRMED
    return CANNOT_ASK if outcome == base.UNSUPPORTED else STILL_WAITING


def sweep(now=None):
    """Run every minute by the systemd timer. Returns a count of what happened."""
    now = now or timezone.now()
    counts = {}
    query_from = now - timedelta(hours=settings.SMPAY_QUERY_WINDOW_HOURS)
    ask_after = now - timedelta(seconds=settings.SMPAY_QUERY_AFTER_SECONDS)

    open_payments = Payment.objects.filter(
        source=Source.STK, flag="", status__in=services.OPEN_FOR_CHECK, created_at__lte=ask_after
    ).order_by("created_at")
    for payment in open_payments.iterator():
        if payment.created_at < query_from:
            # Too old to keep asking: make sure it is visibly unresolved, then leave it to an admin.
            result = SKIPPED
            if payment.status != Status.UNCONFIRMED:
                services.mark_unconfirmed(payment, reason="no_answer")
                result = NOW_UNCONFIRMED
        else:
            result = check_payment(payment.pk, now=now)
        counts[result] = counts.get(result, 0) + 1

    retry_from = now - timedelta(hours=settings.SMPAY_QUERY_WINDOW_HOURS)
    waiting = RawCallback.objects.filter(processed_at__isnull=True, kind="stk",
                                         received_at__gte=retry_from,
                                         error__startswith=services.UNKNOWN_REQUEST_ERROR)
    for raw in waiting.iterator():
        provider = channels.provider_by_name(raw.provider)
        if provider is not None:
            services.process_raw(raw, provider)
            if raw.processed_at:
                counts["callbacks_matched"] = counts.get("callbacks_matched", 0) + 1

    # Normally released the moment the push settles; this catches anything missed.
    released = services.release_holds()
    if released:
        counts["holds_released"] = released
    return counts


PULL_MAX_HOURS = 48  # the documentation: transactions of the last 48 hours


def pull_recent(channel, *, hours, shortcode=None, now=None):
    """Recover C2B payments whose confirmation never arrived (Pull Transactions).
    Each transaction not already known is saved raw first and processed like a confirmation,
    so it can only add a payment that is missing. Returns a count of what happened."""
    from .providers.daraja import DarajaProvider, c2b_shortcode

    now = now or timezone.now()
    hours = min(hours, PULL_MAX_HOURS)
    provider = DarajaProvider(channel)
    shortcode = shortcode or c2b_shortcode(channel)
    counts = {"fetched": 0, "known": 0, "added": 0, "problems": 0}
    offset = 0
    while True:
        items = provider.pull(shortcode, now - timedelta(hours=hours), now, offset)
        if not items:
            break
        for item in items:
            counts["fetched"] += 1
            body = json.dumps(item, sort_keys=True).encode()
            receipt = str(item.get("transactionId") or "")
            if (receipt and Payment.objects.filter(receipt=receipt).exists()) or \
                    RawCallback.objects.filter(kind="pull", body=body).exists():
                counts["known"] += 1
                continue
            raw = services.receive_callback(provider, "pull", body=body,
                                            headers={"pull_channel": channel})
            if not raw.processed_at:
                counts["problems"] += 1  # left in the admin's unmatched list
            elif raw.error == "duplicate":
                counts["known"] += 1
            else:
                counts["added"] += 1
        offset += len(items)
        if offset > 10000:  # a shop never has this many in 48 hours; stop a runaway loop
            break
    return counts
