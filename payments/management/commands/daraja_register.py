from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from payments import phones
from payments.models import Channel
from payments.providers.daraja import (AuthError, DarajaProvider, TransportError, c2b_shortcode,
                                       hook_url, url_problems)


class Command(BaseCommand):
    help = ("Register this app's URLs with Daraja: C2B confirmation and validation (default), "
            "or Pull Transactions (--pull). In production each is a one-time call; changing "
            "them later needs a deletion on the Daraja portal first. Prints no secrets.")

    def add_arguments(self, parser):
        parser.add_argument("channel", choices=[Channel.MPESA_TILL, Channel.MPESA_PAYBILL])
        parser.add_argument("--pull", action="store_true", help="Register for Pull Transactions.")
        parser.add_argument("--nominated-number",
                            help="With --pull: the Safaricom number tied to the business account.")
        parser.add_argument("--shortcode", help="Override the shortcode (VERIFY for a till).")
        parser.add_argument("--yes", action="store_true",
                            help="Needed in production, where this cannot simply be redone.")

    def handle(self, channel, pull, nominated_number, shortcode, yes, **options):
        if not (settings.PUBLIC_BASE_URL and settings.CALLBACK_SECRET):
            raise CommandError("PUBLIC_BASE_URL and CALLBACK_SECRET must be set first.")
        if not settings.PUBLIC_BASE_URL.startswith("https://") and \
                settings.PAYMENT_PROVIDER_MODE == "production":
            raise CommandError("Production URLs must be HTTPS.")
        problems = url_problems(hook_url("c2b/v" if not pull else "pull"))
        if problems:
            raise CommandError(f"Safaricom blocks URLs containing {', '.join(problems)}. "
                               "Choose a CALLBACK_SECRET without those words.")
        if settings.PAYMENT_PROVIDER_MODE == "production" and not yes:
            raise CommandError("Production: this is a one-time call. Check the shortcode and "
                               "domain, then run again with --yes.")
        shortcode = shortcode or c2b_shortcode(channel)
        provider = DarajaProvider(channel)
        self.stdout.write(f"Mode: {settings.PAYMENT_PROVIDER_MODE}, shortcode: {shortcode}")
        try:
            if pull:
                number = phones.normalize(nominated_number or "")
                if not number:
                    raise CommandError("--pull needs --nominated-number (a Safaricom number).")
                ok, answer = provider.register_pull(shortcode, number)
            else:
                ok, answer = provider.register_c2b_urls(shortcode)
        except (AuthError, TransportError) as error:
            raise CommandError(f"{channel}: {error}") from error
        summary = {k: v for k, v in answer.items() if k in (
            "ResponseCode", "ResponseDescription", "ResponseStatus", "errorCode", "errorMessage")}
        if not ok:
            raise CommandError(f"{channel}: refused: {summary}")
        self.stdout.write(self.style.SUCCESS(f"{channel}: registered: {summary}"))
