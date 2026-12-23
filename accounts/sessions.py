"""Session bookkeeping for the 12-hour limit and the idle PIN lock (AGENTS.md section 8)."""

import time

from django.contrib.sessions.models import Session
from django.utils import timezone

LOGIN_AT = "smpay_login_at"
LAST_SEEN = "smpay_last_seen"
LOCKED = "smpay_locked"
PIN_FAILURES = "smpay_pin_failures"


def start(request):
    """Call straight after django.contrib.auth.login()."""
    now = time.time()
    request.session[LOGIN_AT] = now
    request.session[LAST_SEEN] = now
    request.session[LOCKED] = False
    request.session[PIN_FAILURES] = 0


def end_all_for(user):
    """Delete every session of this user, so a disable or reset takes effect at once."""
    user_id = str(user.pk)
    ended = 0
    for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
        if session.get_decoded().get("_auth_user_id") == user_id:
            session.delete()
            ended += 1
    return ended
