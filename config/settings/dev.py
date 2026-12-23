from .base import *  # noqa: F403

DEBUG = True
SECRET_KEY = "dev-only-not-secret"
# Not "*": the websocket Origin check uses this list, so dev behaves like production.
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
STATIC_ROOT.mkdir(exist_ok=True)  # noqa: F405

import sys  # noqa: E402

if "test" in sys.argv:
    SMPAY_RATE_LIMITS = False  # one test process shares the counters; ratelimit tests turn it on
    # Argon2 is deliberately slow; tests hash hundreds of passwords and PINs.
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
