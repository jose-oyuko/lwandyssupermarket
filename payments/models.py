from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Channel(models.TextChoices):
    KCB = "kcb", "KCB"
    MPESA_PAYBILL = "mpesa_paybill", "M-Pesa paybill"
    MPESA_TILL = "mpesa_till", "M-Pesa till"


class Status(models.TextChoices):
    INITIATING = "INITIATING", "Sending"
    PENDING = "PENDING", "Waiting for customer"
    UNCONFIRMED = "UNCONFIRMED", "Unconfirmed"
    FAILED = "FAILED", "Failed"
    PAID = "PAID", "Paid"


OPEN_STATUSES = [Status.INITIATING, Status.PENDING, Status.UNCONFIRMED]

# AGENTS.md section 5. PAID is final; FAILED -> PAID needs a receipt (checked in services).
TRANSITIONS = {
    Status.INITIATING: {Status.PENDING, Status.FAILED, Status.UNCONFIRMED},
    Status.PENDING: {Status.PAID, Status.FAILED, Status.UNCONFIRMED},
    Status.UNCONFIRMED: {Status.PAID, Status.FAILED},
    Status.FAILED: {Status.PAID},
    Status.PAID: set(),
}


class Source(models.TextChoices):
    STK = "stk", "STK push"
    MANUAL = "manual", "Paid by customer"


class Flag(models.TextChoices):
    NONE = "", "None"
    AMOUNT_MISMATCH = "amount_mismatch", "Amount does not match"
    RECEIPT_CONFLICT = "receipt_conflict", "Receipt already on another payment"
    PAID_WITHOUT_RECEIPT = "paid_without_receipt", "Reported paid without a receipt"
    # Manual payments (7.5). Both stop a claim.
    HELD = "held", "Held: a push may be this same payment"
    MERGED = "merged", "Same payment as a push"


# A manual payment with one of these flags cannot be claimed.
CLAIM_BLOCKING_FLAGS = [Flag.HELD, Flag.MERGED]


class Payment(models.Model):
    channel = models.CharField(max_length=20, choices=Channel.choices)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.STK)
    amount = models.PositiveIntegerField(help_text="Whole shillings")
    phone = models.CharField(max_length=20, help_text="2547XXXXXXXX or 2541XXXXXXXX; "
                             "masked (2547*****126) or empty for manual payments")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.INITIATING)
    request_id = models.CharField(max_length=100, null=True, blank=True)
    receipt = models.CharField(max_length=40, null=True, blank=True)
    result_code = models.CharField(max_length=40, blank=True)
    flag = models.CharField(max_length=30, choices=Flag.choices, blank=True, default="")
    reported_amount = models.PositiveIntegerField(null=True, blank=True)
    initiated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                     on_delete=models.PROTECT, related_name="+")
    claimed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.PROTECT, related_name="+")
    claimed_at = models.DateTimeField(null=True, blank=True)
    pos_receipt_no = models.CharField(max_length=40, null=True, blank=True)
    form_token = models.UUIDField(null=True, blank=True, unique=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    # A manual notice that turned out to be the same money as a push. The push keeps the
    # receipt; this row stays for the record and is never claimable or counted.
    merged_into = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="merged")

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount_positive"),
            models.CheckConstraint(condition=Q(status__in=Status.values), name="payment_status_valid"),
            models.CheckConstraint(condition=Q(claimed_by__isnull=True) | Q(status=Status.PAID),
                                   name="payment_claimed_only_if_paid"),
            models.UniqueConstraint(fields=["channel", "request_id"],
                                    condition=Q(request_id__isnull=False),
                                    name="payment_unique_channel_request"),
            models.UniqueConstraint(fields=["receipt"], condition=Q(receipt__isnull=False),
                                    name="payment_unique_receipt"),
            models.CheckConstraint(
                condition=Q(merged_into__isnull=True) | Q(flag="merged", claimed_by__isnull=True,
                                                          receipt__isnull=True),
                name="payment_merged_never_claimed"),
            # Money rule 6: one unresolved push per phone, enforced even under races.
            models.UniqueConstraint(fields=["phone"],
                                    condition=Q(source=Source.STK, status__in=OPEN_STATUSES),
                                    name="payment_one_open_push_per_phone"),
        ]

    def __str__(self):
        return f"Payment {self.pk} KES {self.amount} {self.status}"

    @property
    def is_open(self):
        return self.status in OPEN_STATUSES

    @property
    def is_claimed(self):
        return self.claimed_by_id is not None

    def can_be_claimed_by(self, user):
        return (self.status == Status.PAID and not self.is_claimed
                and self.flag not in CLAIM_BLOCKING_FLAGS
                and (self.initiated_by_id is None or self.initiated_by_id == user.pk))

    def delete(self, *args, **kwargs):
        raise PermissionError("Payments are never deleted.")


class RawCallback(models.Model):
    """Every callback body exactly as received, saved before it is processed (money rule 8)."""

    provider = models.CharField(max_length=20)
    kind = models.CharField(max_length=20)
    headers = models.JSONField(default=dict)
    body = models.BinaryField()
    source_ip = models.GenericIPAddressField(null=True, blank=True)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)
    payment = models.ForeignKey(Payment, null=True, blank=True, on_delete=models.PROTECT,
                                related_name="callbacks")

    class Meta:
        ordering = ["-received_at", "-id"]

    def delete(self, *args, **kwargs):
        raise PermissionError("Raw callbacks are never deleted.")
