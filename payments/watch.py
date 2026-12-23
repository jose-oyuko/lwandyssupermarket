"""Run by the sweep every minute: records a heartbeat and alerts the owner (Telegram) about
payments that need a person. The same problem is re-sent only when it changes or every
SMPAY_ALERT_REPEAT_HOURS."""

from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from core import alerts
from core.models import MonitorState

from .models import Flag, Payment, RawCallback, Status

HEARTBEAT = "sweep_heartbeat"


def beat(now=None):
    MonitorState.objects.update_or_create(key=HEARTBEAT,
                                          defaults={"updated_at": now or timezone.now()})


def sweep_age_seconds(now=None):
    state = MonitorState.objects.filter(key=HEARTBEAT).first()
    if state is None:
        return None
    return ((now or timezone.now()) - state.updated_at).total_seconds()


def _ids(rows):
    return list(rows.order_by("pk").values_list("pk", flat=True)[:50])


def _short(ids):
    shown = ", ".join(f"#{i}" for i in ids[:10])
    return shown + (" …" if len(ids) > 10 else "")


def problems(now=None):
    """topic -> (ids, message). Empty when nothing needs a person."""
    now = now or timezone.now()
    link = f"{settings.PUBLIC_BASE_URL}/payments/unresolved" if settings.PUBLIC_BASE_URL else ""
    minutes = settings.SMPAY_ALERT_UNCONFIRMED_MINUTES
    found = {}

    stuck = _ids(Payment.objects.filter(status=Status.UNCONFIRMED, flag="",
                                        created_at__lte=now - timedelta(minutes=minutes)))
    if stuck:
        found["unconfirmed"] = (stuck, f"{len(stuck)} payment(s) still unconfirmed after "
                                       f"{minutes} minutes: {_short(stuck)}. {link}")

    flagged = _ids(Payment.objects.exclude(flag="").exclude(flag=Flag.MERGED))
    if flagged:
        found["flagged"] = (flagged, f"{len(flagged)} payment(s) need an admin decision "
                                     f"(amount, receipt or held): {_short(flagged)}. {link}")

    unmatched = _ids(RawCallback.objects.filter(processed_at__isnull=True,
                                                received_at__gte=now - timedelta(hours=24)))
    if unmatched:
        found["unmatched"] = (unmatched, f"{len(unmatched)} provider message(s) in the last 24 "
                                         f"hours could not be matched to a payment. {link}")
    return found


def check_and_alert(now=None):
    """Returns the topics alerted this time."""
    now = now or timezone.now()
    repeat = timedelta(hours=settings.SMPAY_ALERT_REPEAT_HOURS)
    current = problems(now)
    sent = []
    for topic in ("unconfirmed", "flagged", "unmatched"):
        state = MonitorState.objects.filter(key=f"alert:{topic}").first()
        if topic not in current:
            if state is not None and state.value:
                state.value, state.updated_at = "", now
                state.save()
            continue
        ids, message = current[topic]
        fingerprint = ",".join(map(str, ids))
        if state is not None and state.value == fingerprint and now - state.updated_at < repeat:
            continue
        if alerts.send(message) or not alerts.configured():
            MonitorState.objects.update_or_create(key=f"alert:{topic}",
                                                  defaults={"value": fingerprint, "updated_at": now})
            sent.append(topic)
    return sent
