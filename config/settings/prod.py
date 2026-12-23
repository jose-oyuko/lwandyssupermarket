import os
from urllib.parse import urlsplit

from .base import *  # noqa: F403

DEBUG = False
SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]

PUBLIC_BASE_URL = os.environ["PUBLIC_BASE_URL"].rstrip("/")
ALLOWED_HOSTS = [urlsplit(PUBLIC_BASE_URL).hostname, "localhost", "127.0.0.1"]
CSRF_TRUSTED_ORIGINS = [PUBLIC_BASE_URL]

# Caddy terminates HTTPS and redirects HTTP, so Django does not redirect.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SECURE_HSTS_SECONDS = 31536000  # one year (Phase 8); not preloaded
SECURE_HSTS_INCLUDE_SUBDOMAINS = True  # only names under the app's own host
# W008: Caddy redirects HTTP to HTTPS. W021: no HSTS preload list on purpose.
SILENCED_SYSTEM_CHECKS = ["security.W008", "security.W021"]

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "servestatic.storage.CompressedManifestStaticFilesStorage"},
}
