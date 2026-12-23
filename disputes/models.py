from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Dispute(models.Model):
    """A question about who a paid payment belongs to (AGENTS.md section 5). Never deleted."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        RESOLVED = "resolved", "Decided"

    class Decision(models.TextChoices):
        NONE = "", "Not decided"
        REASSIGNED = "reassigned", "Moved to another cashier"
        RELEASED = "released", "Settlement released"
        REJECTED = "rejected", "Rejected: nothing to change"

    payment = models.ForeignKey("payments.Payment", on_delete=models.PROTECT, related_name="disputes")
    raised_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reason = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    decision = models.CharField(max_length=12, choices=Decision.choices, blank=True, default="")
    note = models.TextField(blank=True, help_text="The admin's reason for the decision")
    reassigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                      on_delete=models.PROTECT, related_name="+")
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.PROTECT, related_name="+")
    # Money rule 12: decided by an admin the dispute involves, because no other admin exists.
    self_decided = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["payment"], condition=Q(status="open"),
                                    name="dispute_one_open_per_payment"),
            models.CheckConstraint(condition=Q(status__in=["open", "resolved"]),
                                   name="dispute_status_valid"),
            models.CheckConstraint(
                condition=(Q(status="open", decision="", resolved_by__isnull=True)
                           | Q(status="resolved", decision__in=["reassigned", "released", "rejected"],
                               resolved_by__isnull=False)),
                name="dispute_decided_when_resolved"),
        ]

    def __str__(self):
        return f"Dispute {self.pk} on payment {self.payment_id} ({self.status})"

    @property
    def is_open(self):
        return self.status == self.Status.OPEN

    def delete(self, *args, **kwargs):
        raise PermissionError("Disputes are never deleted.")
