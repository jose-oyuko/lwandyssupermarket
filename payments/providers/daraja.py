"""Safaricom Daraja: M-Pesa Express (STK push) for the mpesa_till and mpesa_paybill channels.

Built from the official portal documentation (Authorization, M-Pesa Express Simulate, M-Pesa
Express Query), downloaded 2026-12-23 into docs/daraja/. Where the documentation is silent, the
code takes the cautious reading and says so; those points are marked VERIFY."""

import base64
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from ..models import Channel
from .base import (ACCEPTED, FAILED, PAID, PENDING, REJECTED, UNKNOWN, InitiateResult, Provider,
                   StkResult)

log = logging.getLogger(__name__)

NAIROBI = ZoneInfo("Africa/Nairobi")
TOKEN_PATH = "/oauth/v1/generate?grant_type=client_credentials"
STK_PATH = "/mpesa/stkpush/v1/processrequest"
QUERY_PATH = "/mpesa/stkpushquery/v1/query"
TRANSACTION_DESC = "Payment"  # 1 to 13 characters


class TransportError(Exception):
    """No HTTP answer at all (timeout, connection refused, DNS...). Never a payment failure."""


def _http(method, url, *, headers, body=None, timeout):
    """Returns (status, parsed JSON or {}). Raises TransportError when there is no answer."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise TransportError(str(error)) from error
    try:
        return status, json.loads(raw or b"{}")
    except ValueError:
        return status, {}


def channel_config(channel):
    """Settings for one channel. VERIFY (7.2): for a till, BusinessShortCode is the store
    (head office) number and PartyB the till; for a paybill both are the paybill."""
    s = settings.PAYMENT_CHANNEL_SETTINGS
    if channel == Channel.MPESA_TILL:
        return {
            "key": s["MPESA_TILL_CONSUMER_KEY"], "secret": s["MPESA_TILL_CONSUMER_SECRET"],
            "shortcode": s["MPESA_TILL_STORE_NUMBER"], "party_b": s["MPESA_TILL_NUMBER"],
            "passkey": s["MPESA_TILL_PASSKEY"], "type": "CustomerBuyGoodsOnline",
            "account_reference": "",
        }
    if channel == Channel.MPESA_PAYBILL:
        return {
            "key": s["MPESA_PAYBILL_CONSUMER_KEY"], "secret": s["MPESA_PAYBILL_CONSUMER_SECRET"],
            "shortcode": s["MPESA_PAYBILL_SHORTCODE"], "party_b": s["MPESA_PAYBILL_SHORTCODE"],
            "passkey": s["MPESA_PAYBILL_PASSKEY"], "type": "CustomerPayBillOnline",
            "account_reference": s["MPESA_PAYBILL_ACCOUNT_REFERENCE"],
        }
    raise ValueError(f"{channel} is not a Daraja channel")


def password(shortcode, passkey, timestamp):
    """base64(Shortcode + Passkey + Timestamp), as the documentation defines it."""
    return base64.b64encode(f"{shortcode}{passkey}{timestamp}".encode()).decode()


def timestamp(now=None):
    """YYYYMMDDHHmmss. The documentation gives no time zone; Kenyan time is used (VERIFY)."""
    return (now or timezone.now()).astimezone(NAIROBI).strftime("%Y%m%d%H%M%S")


def _whole_shillings(value):
    """The callback Amount is a decimal (e.g. 1.00). Anything not whole is treated as a mismatch."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return int(amount) if amount == amount.to_integral_value() else None


class _TokenCache:
    """Access tokens per consumer key, reused until shortly before they expire (7.2)."""

    _lock = threading.Lock()
    _tokens = {}

    @classmethod
    def get(cls, key):
        with cls._lock:
            token, expires = cls._tokens.get(key, (None, 0))
            return token if time.monotonic() < expires else None

    @classmethod
    def put(cls, key, token, lifetime):
        with cls._lock:
            cls._tokens[key] = (token, time.monotonic() + max(lifetime - 60, 0))

    @classmethod
    def clear(cls):
        with cls._lock:
            cls._tokens.clear()


class AuthError(Exception):
    """No token, so nothing was sent to Safaricom."""


class DarajaProvider(Provider):
    name = "daraja"

    def __init__(self, channel=None):
        self.channel = channel
        self.config = channel_config(channel) if channel else None

    # --- plumbing --------------------------------------------------------------------

    def _url(self, path):
        return settings.DARAJA_BASE_URL.rstrip("/") + path

    def _token(self):
        key, secret = self.config["key"], self.config["secret"]
        token = _TokenCache.get(key)
        if token:
            return token
        basic = base64.b64encode(f"{key}:{secret}".encode()).decode()
        try:
            status, data = _http("GET", self._url(TOKEN_PATH), timeout=settings.DARAJA_TIMEOUT,
                                 headers={"Authorization": f"Basic {basic}"})
        except TransportError as error:
            raise AuthError(f"token request failed: {error}") from error
        if status != 200 or not data.get("access_token"):
            raise AuthError(f"token refused: HTTP {status} {data.get('errorCode', '')}".strip())
        try:
            lifetime = int(data.get("expires_in", 0))
        except (TypeError, ValueError):
            lifetime = 0
        _TokenCache.put(key, data["access_token"], lifetime)
        return data["access_token"]

    def _post(self, path, body):
        headers = {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}
        return _http("POST", self._url(path), headers=headers, body=body,
                     timeout=settings.DARAJA_TIMEOUT)

    def _signed(self):
        ts = timestamp()
        return {"BusinessShortCode": self.config["shortcode"],
                "Password": password(self.config["shortcode"], self.config["passkey"], ts),
                "Timestamp": ts}

    def callback_url(self):
        return f"{settings.PUBLIC_BASE_URL.rstrip('/')}/hooks/{settings.CALLBACK_SECRET}/d/stk"

    def account_reference(self, payment):
        return (self.config["account_reference"] or f"SM{payment.pk}")[:12]

    # --- interface -------------------------------------------------------------------

    def initiate(self, payment):
        body = {
            **self._signed(),
            "TransactionType": self.config["type"],
            "Amount": payment.amount,
            "PartyA": payment.phone,
            "PartyB": self.config["party_b"],
            "PhoneNumber": payment.phone,
            "CallBackURL": self.callback_url(),
            "AccountReference": self.account_reference(payment),
            "TransactionDesc": TRANSACTION_DESC,
        }
        try:
            status, data = self._post(STK_PATH, body)
        except AuthError as error:
            # Failed before the push request was made, so no prompt reached the customer.
            log.warning("Daraja %s: %s", self.channel, error)
            return InitiateResult(REJECTED, result_code="auth_failed")
        except TransportError:
            return InitiateResult(UNKNOWN, result_code="no_answer")  # money rule 4

        code = str(data.get("ResponseCode", ""))
        if status == 200 and code == "0" and data.get("CheckoutRequestID"):
            return InitiateResult(ACCEPTED, request_id=data["CheckoutRequestID"], result_code="0")
        error_code = str(data.get("errorCode") or code or f"http_{status}")
        if 400 <= status < 500 or (status == 200 and code not in ("", "0")):
            return InitiateResult(REJECTED, result_code=error_code)
        return InitiateResult(UNKNOWN, result_code=error_code)  # 5xx or unreadable: may have gone out

    def query(self, payment):
        """Documented answer: ResponseCode "0" with ResultCode ("0" paid, anything else failed).
        Any other answer (the documentation does not describe an in-progress one) is PENDING."""
        body = {**self._signed(), "CheckoutRequestID": payment.request_id}
        try:
            status, data = self._post(QUERY_PATH, body)
        except (AuthError, TransportError) as error:
            log.warning("Daraja query for payment %s: %s", payment.pk, error)
            return PENDING
        if status == 200 and str(data.get("ResponseCode")) == "0" and "ResultCode" in data:
            return PAID if str(data["ResultCode"]) == "0" else FAILED
        return PENDING

    def parse_stk_callback(self, body):
        callback = json.loads(body)["Body"]["stkCallback"]
        result_code = str(callback["ResultCode"])
        request_id = callback["CheckoutRequestID"]
        if result_code != "0":
            return StkResult(request_id=request_id, outcome=FAILED, result_code=result_code)
        items = {item.get("Name"): item.get("Value")
                 for item in callback.get("CallbackMetadata", {}).get("Item", [])}
        receipt = items.get("MpesaReceiptNumber")
        return StkResult(request_id=request_id, outcome=PAID,
                         receipt=str(receipt) if receipt else None,
                         amount=_whole_shillings(items.get("Amount")), result_code="0")

    def parse_payment_notice(self, body):
        raise NotImplementedError("C2B confirmation arrives in phase 6.")

    def verify_request(self, request):
        """Safaricom's callback IPs are not published on the portal (VERIFY with Safaricom).
        With a list configured, only those addresses are accepted. Without one, sandbox accepts
        any address; production channels are not enabled at all (see channels.py)."""
        allowed = settings.DARAJA_CALLBACK_IPS
        if not allowed:
            return settings.PAYMENT_PROVIDER_MODE != "production"
        return request.META.get("REMOTE_ADDR") in allowed
