"""Which payment channels are enabled, and which provider serves each (AGENTS.md 2 and 7.1)."""

from django.conf import settings

from .models import Channel
from .providers.daraja import DarajaProvider
from .providers.fake import FakeProvider

# A channel is enabled only when every one of these settings has a value.
# Provisional until the VERIFY items in 7.2 and 7.3 are confirmed (phases 3 and 5).
REQUIRED_SETTINGS = {
    Channel.KCB: ["KCB_CONSUMER_KEY", "KCB_CONSUMER_SECRET", "KCB_TOKEN_URL", "KCB_BASE_URL",
                  "KCB_SHORT_CODE", "KCB_PASSKEY"],
    Channel.MPESA_PAYBILL: ["MPESA_PAYBILL_CONSUMER_KEY", "MPESA_PAYBILL_CONSUMER_SECRET",
                            "MPESA_PAYBILL_SHORTCODE", "MPESA_PAYBILL_PASSKEY"],
    Channel.MPESA_TILL: ["MPESA_TILL_CONSUMER_KEY", "MPESA_TILL_CONSUMER_SECRET",
                         "MPESA_TILL_STORE_NUMBER", "MPESA_TILL_NUMBER", "MPESA_TILL_PASSKEY"],
}

# KCB arrives with phase 3 (deferred: the Buni portal is down).
REAL_PROVIDERS = {
    Channel.MPESA_PAYBILL: DarajaProvider,
    Channel.MPESA_TILL: DarajaProvider,
}


def is_test_mode():
    return settings.PAYMENT_PROVIDER_MODE == "fake"


def _configured(channel):
    values = settings.PAYMENT_CHANNEL_SETTINGS
    if not (settings.CALLBACK_SECRET and settings.PUBLIC_BASE_URL):
        return False  # nowhere for the provider to send its answer
    if (REAL_PROVIDERS.get(channel) is DarajaProvider and settings.PAYMENT_PROVIDER_MODE == "production"
            and not settings.DARAJA_CALLBACK_IPS):
        return False  # live callbacks only from Safaricom's addresses (VERIFY the list)
    return all(values.get(name) for name in REQUIRED_SETTINGS[channel])


def enabled_channels():
    """Enabled channels, the default channel first."""
    if is_test_mode():
        channels = [c for c in Channel if c.value in settings.FAKE_CHANNELS]
    else:
        channels = [c for c in Channel if c in REAL_PROVIDERS and _configured(c)]
    channels.sort(key=lambda c: c != settings.DEFAULT_CHANNEL)
    return channels


def get_provider(channel):
    if channel not in enabled_channels():
        raise LookupError(f"Channel {channel} is not enabled.")
    if is_test_mode():
        return FakeProvider()
    return REAL_PROVIDERS[channel](channel)


def provider_for_existing(channel):
    """The provider that handled an existing payment, even if its channel has since been
    switched off. None when there is no such provider (nothing can be asked)."""
    if is_test_mode():
        return FakeProvider()
    cls = REAL_PROVIDERS.get(channel)
    return cls(channel) if cls else None


def provider_by_name(name):
    if name == FakeProvider.name:
        return FakeProvider() if is_test_mode() else None
    for cls in REAL_PROVIDERS.values():
        if cls.name == name:
            return cls()  # parsing callbacks needs no channel settings
    return None


def provider_channels(provider_name):
    if provider_name == FakeProvider.name:
        return list(Channel) if is_test_mode() else []
    return [c for c, cls in REAL_PROVIDERS.items() if cls.name == provider_name]
