import os
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parents[2]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "channels",
    "accounts",
    "audit",
    "payments",
    "disputes",
    "reports",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "servestatic.middleware.ServeStaticMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Every view needs a login unless marked @login_not_required.
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "accounts.middleware.SessionGuardMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "accounts.context_processors.session_settings",
                "payments.context_processors.payment_mode",
            ]
        },
    }
]

DATABASES = {
    "default": dj_database_url.config(
        default="postgres://smpay:smpay@localhost:5432/smpay", conn_max_age=0
    )
}

# Must exist before the first migration is ever applied.
AUTH_USER_MODEL = "accounts.User"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher"]
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 6},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "home"

# Section 8: sessions end 12 hours after login; cookies are HttpOnly and SameSite.
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True  # pages send the token from a meta tag instead
CSRF_COOKIE_SAMESITE = "Lax"

SMPAY_LOGIN_MAX_FAILURES = 5
SMPAY_LOGIN_LOCK_MINUTES = 15  # an admin can unlock sooner with a password reset
SMPAY_IDLE_LOCK_SECONDS = 2 * 60
# The server locks a little later than the screen, as a backstop for a closed or frozen tab.
SMPAY_IDLE_LOCK_GRACE_SECONDS = 30
SMPAY_PIN_MAX_FAILURES = 3
SMPAY_SESSION_MAX_SECONDS = SESSION_COOKIE_AGE

# One worker, so websocket groups can live in memory (section 10.1). No Redis.
CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}

# --- Payments (section 7.1). Values come from the server's .env file. ---
PAYMENT_PROVIDER_MODE = os.environ.get("PAYMENT_PROVIDER_MODE", "fake")
if PAYMENT_PROVIDER_MODE not in ("fake", "sandbox", "production"):
    raise ValueError("PAYMENT_PROVIDER_MODE must be fake, sandbox or production")
DEFAULT_CHANNEL = os.environ.get("DEFAULT_CHANNEL", "kcb")
# Channels offered in fake mode, comma separated.
FAKE_CHANNELS = [c.strip() for c in os.environ.get("FAKE_CHANNELS", "kcb").split(",") if c.strip()]
CALLBACK_SECRET = os.environ.get("CALLBACK_SECRET", "")
# The https address Caddy serves; callback URLs are built from it. prod.py requires it.
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
DARAJA_BASE_URL = (
    "https://api.safaricom.co.ke" if PAYMENT_PROVIDER_MODE == "production"
    else "https://sandbox.safaricom.co.ke"
)
DARAJA_TIMEOUT = 30  # seconds; no answer in time means UNCONFIRMED, never FAILED
# Addresses Safaricom sends callbacks from, comma separated. Not published on the portal:
# get the current list from Safaricom before go-live. Required in production mode.
DARAJA_CALLBACK_IPS = [ip.strip() for ip in os.environ.get("DARAJA_CALLBACK_IPS", "").split(",") if ip.strip()]
PAYMENT_CHANNEL_SETTINGS = {
    name: os.environ.get(name, "")
    for name in (
        "KCB_CONSUMER_KEY", "KCB_CONSUMER_SECRET", "KCB_TOKEN_URL", "KCB_BASE_URL",
        "KCB_SHORT_CODE", "KCB_SHARED_SHORT_CODE", "KCB_PASSKEY", "KCB_INVOICE_NUMBER",
        "KCB_IPN_PUBLIC_KEY_PATH",
        "MPESA_PAYBILL_CONSUMER_KEY", "MPESA_PAYBILL_CONSUMER_SECRET", "MPESA_PAYBILL_SHORTCODE",
        "MPESA_PAYBILL_PASSKEY", "MPESA_PAYBILL_ACCOUNT_REFERENCE",
        "MPESA_TILL_CONSUMER_KEY", "MPESA_TILL_CONSUMER_SECRET", "MPESA_TILL_STORE_NUMBER",
        "MPESA_TILL_NUMBER", "MPESA_TILL_PASSKEY",
    )
}
# Missing callbacks (phase 4). A customer normally answers the prompt within a minute.
SMPAY_QUERY_AFTER_SECONDS = 30  # first status question to the provider
SMPAY_PENDING_TIMEOUT_SECONDS = 90  # still no answer: UNCONFIRMED (still asked each minute)
SMPAY_INITIATING_TIMEOUT_SECONDS = 120  # interrupted while sending: UNCONFIRMED, never re-sent
SMPAY_QUERY_WINDOW_HOURS = 24  # after this, stop asking and leave it to an admin

# VERIFY with each provider: the largest single payment they accept.
SMPAY_MAX_AMOUNT = int(os.environ.get("SMPAY_MAX_AMOUNT", "250000"))

LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Africa/Nairobi"
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

APP_VERSION = os.environ.get("APP_VERSION", "dev")

# Phase 8: alerts to the owner's Telegram, and when to raise them.
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
SMPAY_ALERT_UNCONFIRMED_MINUTES = 10
SMPAY_ALERT_REPEAT_HOURS = 6
SMPAY_SWEEP_STALE_SECONDS = 300
SMPAY_RATE_LIMITS = True

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
