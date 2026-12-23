from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts import services
from accounts.models import User
from audit.service import record


class Command(BaseCommand):
    help = (
        "Create an admin with a temporary password, printed once. "
        "With --reset, give an existing admin a new temporary password and unlock it."
    )

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--name", default="", help="Display name")
        parser.add_argument("--reset", action="store_true",
                            help="Reset an existing admin instead of creating one")

    @transaction.atomic
    def handle(self, username, name, reset, **options):
        existing = User.objects.filter(username__iexact=username).first()
        if reset:
            if existing is None or not existing.is_admin:
                raise CommandError(f"No admin called {username!r}.")
            existing.is_active = True
            existing.save(update_fields=["is_active"])
            password = services.reset_credentials(actor=None, user=existing)
            record("admin_reset_by_command", obj=existing)
            user = existing
        else:
            if existing is not None:
                raise CommandError(f"{username!r} already exists. Use --reset to reset it.")
            try:
                User.username_validator(username)
            except ValidationError as error:
                raise CommandError(error.messages[0]) from error
            user, password = services.create_user(
                actor=None, username=username, first_name=name, role=User.Role.ADMIN
            )
        self.stdout.write(f"Admin: {user.username}")
        self.stdout.write(f"Temporary password: {password}")
        self.stdout.write("It must be changed at first login, then a PIN is set.")
