import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate
from django.db import transaction
from django.utils import timezone

from audit.service import record

from . import sessions
from .models import User

WRONG_LOGIN = "Wrong username or password."
LOCKED_OUT = "This account is locked after too many failed logins. Try again later or ask an admin."

# No 0/O, 1/l/I: temporary passwords are read out loud or copied by hand.
_TEMP_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def temporary_password():
    return "".join(secrets.choice(_TEMP_ALPHABET) for _ in range(10))


def attempt_login(request, username, password):
    """Returns (user, None) on success or (None, error message). Counts failures and locks."""
    now = timezone.now()
    known = User.objects.filter(username=username).first()
    if known is not None and known.is_locked(now):
        record("login_refused_locked", obj=known, request=request)
        return None, LOCKED_OUT

    user = authenticate(request, username=username, password=password)
    if user is not None:
        if user.failed_attempts or user.locked_until:
            User.objects.filter(pk=user.pk).update(failed_attempts=0, locked_until=None)
        return user, None

    if known is None:
        record("login_failed_unknown_user", request=request)
        return None, WRONG_LOGIN

    with transaction.atomic():
        known = User.objects.select_for_update().get(pk=known.pk)
        known.failed_attempts += 1
        locked = known.failed_attempts >= settings.SMPAY_LOGIN_MAX_FAILURES
        if locked:
            known.failed_attempts = 0
            known.locked_until = now + timedelta(minutes=settings.SMPAY_LOGIN_LOCK_MINUTES)
        known.save(update_fields=["failed_attempts", "locked_until"])
    if locked:
        record("account_locked", obj=known, request=request,
               after={"locked_until": known.locked_until.isoformat()})
        return None, LOCKED_OUT
    record("login_failed", obj=known, request=request,
           after={"failed_attempts": known.failed_attempts})
    return None, WRONG_LOGIN


def create_user(*, actor, username, first_name, role, request=None):
    password = temporary_password()
    user = User(username=username, first_name=first_name, role=role, must_change_password=True)
    user.set_password(password)
    user.save()
    record("user_created", actor=actor, obj=user, request=request,
           after={"username": username, "role": role})
    return user, password


def set_active(*, actor, user, active, request=None):
    before = {"is_active": user.is_active}
    user.is_active = active
    user.save(update_fields=["is_active"])
    ended = 0 if active else sessions.end_all_for(user)
    record("user_enabled" if active else "user_disabled", actor=actor, obj=user, request=request,
           before=before, after={"is_active": active, "sessions_ended": ended})


def reset_credentials(*, actor, user, request=None):
    """New temporary password, PIN cleared, lockout cleared, every session ended."""
    password = temporary_password()
    user.set_password(password)
    user.must_change_password = True
    user.pin_hash = ""
    user.failed_attempts = 0
    user.locked_until = None
    user.save()
    ended = sessions.end_all_for(user)
    record("password_reset", actor=actor, obj=user, request=request,
           after={"sessions_ended": ended})
    return password


def is_last_active_admin(user):
    return (
        user.is_admin
        and user.is_active
        and not User.objects.filter(role=User.Role.ADMIN, is_active=True).exclude(pk=user.pk).exists()
    )
