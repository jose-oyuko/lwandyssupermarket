"""A provider that moves no money. Used in development, tests and TEST MODE.

The customer's side is simulated from the payment's status page (see views.simulate),
and those simulated callbacks go through the same pipeline as real ones."""

import json
import secrets
import uuid
from datetime import UTC, datetime

from .base import ACCEPTED, PENDING, InitiateResult, PaymentNotice, Provider, StkResult


class FakeProvider(Provider):
    name = "fake"

    def initiate(self, payment):
        return InitiateResult(ACCEPTED, request_id=f"fake-{uuid.uuid4().hex}")

    def query(self, payment):
        return PENDING

    def parse_stk_callback(self, body):
        data = json.loads(body)
        return StkResult(
            request_id=data["request_id"],
            outcome=data["outcome"],
            receipt=data.get("receipt"),
            amount=data.get("amount"),
            result_code=data.get("result_code", ""),
        )

    def parse_payment_notice(self, body):
        data = json.loads(body)
        return PaymentNotice(data["receipt"], data["amount"], data.get("phone", ""),
                             datetime.fromisoformat(data["paid_at"]), channel=data["channel"])

    def verify_request(self, request):
        return True

    # Helpers for the simulate buttons and tests.
    @staticmethod
    def notice_body(*, channel, amount, phone="", receipt=None, paid_at=None):
        """A customer paying the shop directly (no push), as a C2B or IPN notice would report."""
        return json.dumps({
            "channel": channel, "amount": amount, "phone": phone,
            "receipt": receipt or "FAKE" + secrets.token_hex(4).upper(),
            "paid_at": (paid_at or datetime.now(UTC)).isoformat(),
        }).encode()

    @staticmethod
    def stk_body(payment, outcome, *, amount=None, receipt=None, result_code=""):
        if outcome == "paid" and receipt is None:
            receipt = "FAKE" + secrets.token_hex(4).upper()
        return json.dumps({
            "request_id": payment.request_id,
            "outcome": outcome,
            "receipt": receipt,
            "amount": payment.amount if amount is None else amount,
            "result_code": result_code,
        }).encode()
