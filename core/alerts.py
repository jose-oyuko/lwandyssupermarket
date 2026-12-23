"""Alerts to the owner's phone through a Telegram bot (owner's choice, Phase 8).

Settings: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID. Without them nothing is sent. Messages never
contain full phone numbers or secrets."""

import json
import logging
import urllib.error
import urllib.request

from django.conf import settings

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/sendMessage"


def configured():
    return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID)


def send(text):
    """Send one message. Returns True when Telegram accepted it. Never raises."""
    if not configured():
        log.info("Alert (Telegram not configured): %s", text)
        return False
    body = json.dumps({"chat_id": settings.TELEGRAM_CHAT_ID, "text": f"Till helper: {text}"[:4000],
                       "disable_web_page_preview": True}).encode()
    request = urllib.request.Request(API.format(token=settings.TELEGRAM_BOT_TOKEN), data=body,
                                     method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        log.warning("Alert not sent: %s", type(error).__name__)  # the URL holds the token
        return False
