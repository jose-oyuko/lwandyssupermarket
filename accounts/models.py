from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Roles, lockout and PIN fields are added in Phase 1."""
