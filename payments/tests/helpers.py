import uuid

from django.test import override_settings
from django.utils import timezone

from payments.models import Channel, Payment, Source, Status

ALL_FAKE = override_settings(
    PAYMENT_PROVIDER_MODE="fake",
    FAKE_CHANNELS=["kcb", "mpesa_paybill", "mpesa_till"],
    DEFAULT_CHANNEL="kcb",
)

PHONE = "254712345678"


def make_payment(user=None, *, status=Status.PENDING, amount=500, phone=PHONE, source=Source.STK,
                 channel=Channel.KCB, **fields):
    if status == Status.PAID:
        fields.setdefault("receipt", "R" + uuid.uuid4().hex[:9].upper())
        fields.setdefault("paid_at", timezone.now())
    if source == Source.STK:
        fields.setdefault("request_id", f"fake-{uuid.uuid4().hex}")
        fields.setdefault("form_token", uuid.uuid4())
    return Payment.objects.create(channel=channel, source=source, amount=amount, phone=phone,
                                  status=status, initiated_by=user, **fields)
