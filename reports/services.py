"""Shift totals and the daily report (AGENTS.md phase 7). A day is midnight to midnight in
Kenyan time. Merged rows (a push's second copy) are never counted: the push carries the money."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce

from disputes.models import Dispute
from payments.models import CLAIM_BLOCKING_FLAGS, OPEN_STATUSES, Channel, Flag, Payment, Source, Status

NAIROBI = ZoneInfo("Africa/Nairobi")


def day_bounds(day):
    start = datetime.combine(day, time.min, tzinfo=NAIROBI)
    return start, start + timedelta(days=1)


def counted():
    """Payments that represent money: never the merged copy."""
    return Payment.objects.filter(merged_into__isnull=True)


def _by_channel(rows):
    totals = {row["channel"]: row for row in rows.values("channel").annotate(
        count=Count("id"), total=Coalesce(Sum("amount"), 0))}
    return [{"channel": Channel(c).label, "count": totals.get(c, {}).get("count", 0),
             "total": totals.get(c, {}).get("total", 0)} for c in Channel
            if c in totals]


def _sum(rows):
    return rows.aggregate(count=Count("id"), total=Coalesce(Sum("amount"), 0))


def shift(user, day):
    """One cashier's day: what they settled, what their pushes did, what is still theirs."""
    start, end = day_bounds(day)
    settled = counted().filter(claimed_by=user, claimed_at__gte=start, claimed_at__lt=end)
    pushes = Payment.objects.filter(source=Source.STK, initiated_by=user,
                                    created_at__gte=start, created_at__lt=end)
    status_counts = dict(pushes.values_list("status").annotate(n=Count("id")))
    return {
        "user": user,
        "day": day,
        "settled": _sum(settled),
        "settled_by_channel": _by_channel(settled),
        "settled_pushes": _sum(settled.filter(source=Source.STK)),
        "settled_manual": _sum(settled.filter(source=Source.MANUAL)),
        "without_pos": settled.filter(pos_receipt_no__isnull=True).count(),
        "settled_rows": settled.order_by("claimed_at"),
        "pushes": [(Status(s).label, status_counts[s]) for s in Status if status_counts.get(s)],
        "pushes_total": sum(status_counts.values()),
        # Still to do, whatever the day: paid pushes reserved for this cashier, not settled.
        "to_settle": counted().filter(initiated_by=user, status=Status.PAID,
                                      claimed_by__isnull=True).order_by("created_at"),
        "open_disputes": Dispute.objects.filter(status=Dispute.Status.OPEN).filter(
            Q(raised_by=user) | Q(payment__claimed_by=user) | Q(payment__initiated_by=user)).count(),
    }


def repeated_pos_receipts(start, end):
    """POS receipt numbers used on more than one payment (split payments are allowed, but
    each must be checked), among numbers recorded on settlements that day."""
    numbers = (counted().filter(claimed_at__gte=start, claimed_at__lt=end,
                                pos_receipt_no__isnull=False)
               .values_list("pos_receipt_no", flat=True).distinct())
    repeated = (counted().filter(pos_receipt_no__in=list(numbers), claimed_by__isnull=False)
                .values("pos_receipt_no").annotate(n=Count("id"), total=Sum("amount"))
                .filter(n__gt=1).order_by("pos_receipt_no"))
    result = []
    for row in repeated:
        row["payments"] = list(counted().filter(pos_receipt_no=row["pos_receipt_no"],
                                                claimed_by__isnull=False)
                               .select_related("claimed_by").order_by("claimed_at"))
        result.append(row)
    return result


def daily(day):
    start, end = day_bounds(day)
    paid_today = counted().filter(status=Status.PAID).annotate(
        when=Coalesce("paid_at", "created_at")).filter(when__gte=start, when__lt=end)
    settled_today = counted().filter(claimed_at__gte=start, claimed_at__lt=end)
    User = get_user_model()

    per_cashier = (settled_today.values("claimed_by", "claimed_by__username")
                   .annotate(count=Count("id"), total=Sum("amount"),
                             without_pos=Count("id", filter=Q(pos_receipt_no__isnull=True)))
                   .order_by("claimed_by__username"))

    return {
        "day": day,
        "paid": _sum(paid_today),
        "paid_by_channel": _by_channel(paid_today),
        "paid_settled": _sum(paid_today.filter(claimed_by__isnull=False)),
        "settled": _sum(settled_today),
        "per_cashier": per_cashier,
        # Still unsettled at the end of the day, from any day (merged copies excluded).
        "unclaimed": counted().filter(status=Status.PAID, claimed_by__isnull=True,
                                      created_at__lt=end).select_related("initiated_by")
        .order_by("created_at"),
        "mismatches": counted().exclude(flag="").exclude(flag__in=CLAIM_BLOCKING_FLAGS)
        .filter(created_at__lt=end).select_related("initiated_by").order_by("created_at"),
        "held": counted().filter(flag=Flag.HELD, created_at__lt=end).order_by("created_at"),
        "unresolved": counted().filter(status__in=OPEN_STATUSES, created_at__lt=end).count(),
        "without_pos": settled_today.filter(pos_receipt_no__isnull=True)
        .select_related("claimed_by").order_by("claimed_at"),
        "repeated_pos": repeated_pos_receipts(start, end),
        "disputes_opened": Dispute.objects.filter(created_at__gte=start, created_at__lt=end).count(),
        "disputes_open": Dispute.objects.filter(status=Dispute.Status.OPEN).count(),
        # Money rule 12: decided by an admin the dispute involved.
        "self_decided": Dispute.objects.filter(self_decided=True, resolved_at__gte=start,
                                               resolved_at__lt=end)
        .select_related("payment", "resolved_by"),
        "single_admin": User.objects.filter(role=User.Role.ADMIN, is_active=True).count() == 1,
    }
