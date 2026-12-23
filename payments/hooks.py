"""Provider callback endpoints (AGENTS.md 7.4). Provider names stay out of the URLs."""

import hmac

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import channels, services
from .models import RawCallback

# Headers worth keeping with the raw body. Never cookies or authorization.
KEPT_HEADERS = {"content-type", "content-length", "user-agent", "x-forwarded-for", "signature"}


def _check_secret(secret):
    expected = settings.CALLBACK_SECRET
    if not expected or not hmac.compare_digest(secret.encode(), expected.encode()):
        raise Http404  # nothing is stored for a wrong path


def _headers(request):
    return {k: v for k, v in request.headers.items() if k.lower() in KEPT_HEADERS}


def _daraja(request, secret, kind):
    """Common checks. Returns (provider, None) to go on, or (None, response) to stop.
    A refused source address is saved for the record (money rule 8) but never processed."""
    _check_secret(secret)
    provider = channels.provider_by_name("daraja")
    if provider is None:
        raise Http404
    if not provider.verify_request(request):
        RawCallback.objects.create(provider=provider.name, kind=kind, headers=_headers(request),
                                   body=request.body, source_ip=request.META.get("REMOTE_ADDR"),
                                   error="Refused: source address not on the Safaricom list")
        return None, HttpResponseForbidden()
    return provider, None


# The documentation defines no reply to a confirmation or a push result; any 200 acknowledges
# it. This is the reply it defines for accepting a C2B validation.
ACCEPTED = {"ResultCode": "0", "ResultDesc": "Accepted"}


@csrf_exempt
@login_not_required
@require_POST
def daraja_stk(request, secret):
    """M-Pesa Express result. Checks: secret path, source address, then (in services) a known
    CheckoutRequestID and a matching amount."""
    provider, refused = _daraja(request, secret, "stk")
    if refused:
        return refused
    services.receive_callback(provider, "stk", body=request.body, headers=_headers(request),
                              source_ip=request.META.get("REMOTE_ADDR"))
    return JsonResponse(ACCEPTED)


@csrf_exempt
@login_not_required
@require_POST
def daraja_c2b(request, secret):
    """C2B confirmation: a customer paid the till or paybill (with or without a push).
    Merged by receipt in services, so a repeat or a push's own copy changes nothing."""
    provider, refused = _daraja(request, secret, "c2b")
    if refused:
        return refused
    services.receive_callback(provider, "c2b", body=request.body, headers=_headers(request),
                              source_ip=request.META.get("REMOTE_ADDR"))
    return JsonResponse(ACCEPTED)


@csrf_exempt
@login_not_required
@require_POST
def daraja_c2b_validation(request, secret):
    """Only called if Safaricom turns on external validation for the shortcode (off by
    default). The shop accepts every payment; the body is kept for the record."""
    provider, refused = _daraja(request, secret, "c2b_validation")
    if refused:
        return refused
    RawCallback.objects.create(provider=provider.name, kind="c2b_validation",
                               headers=_headers(request), body=request.body,
                               source_ip=request.META.get("REMOTE_ADDR"),
                               processed_at=timezone.now(), error="validation: accepted")
    return JsonResponse(ACCEPTED)


@csrf_exempt
@login_not_required
@require_POST
def daraja_pull(request, secret):
    """The CallBackURL given when registering for Pull Transactions. The documentation does
    not say what is sent here, so it is only kept for an admin to read."""
    provider, refused = _daraja(request, secret, "pull_callback")
    if refused:
        return refused
    RawCallback.objects.create(provider=provider.name, kind="pull_callback",
                               headers=_headers(request), body=request.body,
                               source_ip=request.META.get("REMOTE_ADDR"),
                               error="Kept for reading: format not documented")
    return JsonResponse(ACCEPTED)
