from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from payments import channels
from payments.models import Channel
from payments.providers.daraja import AuthError, DarajaProvider, _TokenCache


class Command(BaseCommand):
    help = ("Check a Daraja channel's settings by asking Safaricom for an access token. "
            "Sends no payment. Prints no secrets.")

    def add_arguments(self, parser):
        parser.add_argument("channel", choices=[Channel.MPESA_TILL, Channel.MPESA_PAYBILL])

    def handle(self, channel, **options):
        self.stdout.write(f"Mode: {settings.PAYMENT_PROVIDER_MODE}, host: {settings.DARAJA_BASE_URL}")
        self.stdout.write(f"Enabled channels: {[c.value for c in channels.enabled_channels()] or 'none'}")
        provider = DarajaProvider(channel)
        missing = [k for k in ("key", "secret", "shortcode", "party_b", "passkey") if not provider.config[k]]
        if missing:
            raise CommandError(f"{channel}: missing settings for {', '.join(missing)}")
        _TokenCache.clear()
        try:
            provider._token()
        except AuthError as error:
            raise CommandError(f"{channel}: {error}") from error
        self.stdout.write(self.style.SUCCESS(f"{channel}: access token received"))
        self.stdout.write(f"Callback URL: {settings.PUBLIC_BASE_URL or '(PUBLIC_BASE_URL not set)'}"
                          "/hooks/<secret>/d/stk")
