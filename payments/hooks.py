"""Provider callback endpoints (AGENTS.md 7.4). Provider names stay out of the URLs."""

import hmac

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.http import Http404, HttpResponseForbidden, JsonResponse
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


@csrf_exempt
@login_not_required
@require_POST
def daraja_stk(request, secret):
    """M-Pesa Express result. Checks: secret path, source address, then (in services) a known
    CheckoutRequestID and a matching amount."""
    _check_secret(secret)
    provider = channels.provider_by_name("daraja")
    if provider is None:
        raise Http404
    headers = {k: v for k, v in request.headers.items() if k.lower() in KEPT_HEADERS}
    source_ip = request.META.get("REMOTE_ADDR")
    if not provider.verify_request(request):
        # Saved for the record (money rule 8) but never processed.
        RawCallback.objects.create(provider=provider.name, kind="stk", headers=headers,
                                   body=request.body, source_ip=source_ip,
                                   error="Refused: source address not on the Safaricom list")
        return HttpResponseForbidden()
    services.receive_callback(provider, "stk", body=request.body, headers=headers,
                              source_ip=source_ip)
    # The documentation does not define a reply; any 200 acknowledges receipt.
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})
