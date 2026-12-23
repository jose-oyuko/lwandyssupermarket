from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone


class User(AbstractUser):
    """A cashier or admin. Never deleted: disable it instead (is_active=False)."""

    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        CASHIER = "cashier", "Cashier"

    role = models.CharField(max_length=10, choices=Role.choices, default=Role.CASHIER)
    pin_hash = models.CharField(max_length=128, blank=True)
    must_change_password = models.BooleanField(default=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)

    class Meta(AbstractUser.Meta):
        constraints = [
            models.CheckConstraint(
                condition=models.Q(role__in=["admin", "cashier"]), name="user_role_valid"
            )
        ]

    @property
    def is_admin(self):
        return self.role == self.Role.ADMIN

    @property
    def has_pin(self):
        return bool(self.pin_hash)

    def is_locked(self, now=None):
        return self.locked_until is not None and self.locked_until > (now or timezone.now())

    def set_pin(self, raw_pin):
        self.pin_hash = make_password(raw_pin)

    def check_pin(self, raw_pin):
        return self.has_pin and check_password(raw_pin, self.pin_hash)

    def delete(self, *args, **kwargs):
        raise PermissionError("Users are never deleted. Disable the account instead.")
