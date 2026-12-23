from django.core.management.base import BaseCommand, CommandError

from payments import jobs
from payments.models import Channel
from payments.providers.daraja import AuthError, TransportError


class Command(BaseCommand):
    help = ("Recover M-Pesa payments whose C2B confirmation never arrived (Daraja Pull "
            "Transactions, last 48 hours at most). Only adds payments that are missing.")

    def add_arguments(self, parser):
        parser.add_argument("channel", choices=[Channel.MPESA_TILL, Channel.MPESA_PAYBILL])
        parser.add_argument("--hours", type=int, default=3,
                            help="How far back to look (max 48). Default 3.")
        parser.add_argument("--shortcode", help="Override the shortcode (VERIFY for a till).")

    def handle(self, channel, hours, shortcode, **options):
        if hours < 1:
            raise CommandError("--hours must be at least 1")
        try:
            counts = jobs.pull_recent(channel, hours=hours, shortcode=shortcode)
        except (AuthError, TransportError, ValueError) as error:
            raise CommandError(f"{channel}: {error}") from error
        self.stdout.write(", ".join(f"{name}={n}" for name, n in counts.items()))
