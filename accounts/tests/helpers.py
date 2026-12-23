import time

from accounts import sessions
from accounts.models import User

PASSWORD = "Till-Helper-42"
PIN = "2580"


def make_user(username="cashier1", role=User.Role.CASHIER, *, password=PASSWORD, pin=PIN, **fields):
    fields.setdefault("must_change_password", False)
    user = User(username=username, role=role, **fields)
    user.set_password(password)
    if pin:
        user.set_pin(pin)
    user.save()
    return user


def make_admin(username="admin1", **fields):
    return make_user(username, User.Role.ADMIN, **fields)


def sign_in(client, user):
    """Log in without the login view, with the session state a real login leaves."""
    client.force_login(user)
    session = client.session
    now = time.time()
    session[sessions.LOGIN_AT] = now
    session[sessions.LAST_SEEN] = now
    session[sessions.LOCKED] = False
    session[sessions.PIN_FAILURES] = 0
    session.save()


def set_session(client, **values):
    session = client.session
    for key, value in values.items():
        session[key] = value
    session.save()


def seconds_ago(seconds):
    return time.time() - seconds
