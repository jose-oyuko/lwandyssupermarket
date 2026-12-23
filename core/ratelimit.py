"""Simple fixed-window rate limits in the cache. The app runs one worker (AGENTS.md 10.1), so
the default in-memory cache is shared by every request. No new dependency."""

import time
from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.shortcuts import render


def allow(scope, ident, limit, window):
    """Count one hit; False once `limit` hits were counted in the current `window` seconds."""
    bucket = int(time.time() // window)
    key = f"rl:{scope}:{ident}:{bucket}"
    if cache.add(key, 1, timeout=window + 5):
        return True
    try:
        return cache.incr(key) <= limit
    except ValueError:  # expired between add and incr
        cache.add(key, 1, timeout=window + 5)
        return True


def client_ip(request):
    """Caddy replaces X-Forwarded-For from the internet and Uvicorn (--proxy-headers) puts the
    caller's address in REMOTE_ADDR, so this is the real client."""
    return request.META.get("REMOTE_ADDR") or "unknown"


def too_many(request):
    return render(request, "errors/429.html", status=429)


def limit(scope, *, rate, per, by="user", methods=("POST",)):
    """Decorator: at most `rate` requests per `per` seconds, counted per user or per IP."""

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if settings.SMPAY_RATE_LIMITS and request.method in methods:
                user = getattr(request, "user", None)
                ident = (f"u{user.pk}" if by == "user" and user is not None and user.is_authenticated
                         else f"ip{client_ip(request)}")
                if not allow(scope, ident, rate, per):
                    return too_many(request)
            return view(request, *args, **kwargs)
        return wrapped
    return decorator
