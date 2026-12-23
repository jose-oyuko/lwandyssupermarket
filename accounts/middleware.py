import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import urlencode

from . import sessions

# Requests that never count as activity and are never redirected.
PASS_THROUGH = ("/static/", "/healthz")


class SessionGuardMiddleware:
    """For logged-in users: ends sessions after 12 hours, locks the screen after idling,
    and sends users who still need a new password or a PIN to those screens first."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if not user.is_authenticated or request.path.startswith(PASS_THROUGH):
            return self.get_response(request)

        session = request.session
        now = time.time()
        login_at = session.get(sessions.LOGIN_AT)
        if login_at is None or now - login_at > settings.SMPAY_SESSION_MAX_SECONDS:
            logout(request)
            messages.info(request, "Your session has ended. Please log in again.")
            return self._send_to(request, reverse("accounts:login"))

        path = request.path
        logout_path = reverse("accounts:logout")
        unlock_path = reverse("accounts:unlock")
        if path == logout_path:
            return self.get_response(request)

        idle_limit = settings.SMPAY_IDLE_LOCK_SECONDS + settings.SMPAY_IDLE_LOCK_GRACE_SECONDS
        if not session.get(sessions.LOCKED) and now - session.get(sessions.LAST_SEEN, 0) > idle_limit:
            session[sessions.LOCKED] = True
        if session.get(sessions.LOCKED):
            if path == unlock_path:
                return self.get_response(request)
            target = unlock_path
            if request.method == "GET" and not _is_script(request) and not request.headers.get("HX-Request"):
                target += "?" + urlencode({"next": request.get_full_path()})
            return self._send_to(request, target, status=401)

        setup_path = None
        if user.must_change_password:
            setup_path = reverse("accounts:password_change")
        elif not user.has_pin:
            setup_path = reverse("accounts:pin")
        if setup_path and path != setup_path:
            return self._send_to(request, setup_path)

        if not request.headers.get("X-Smpay-Background"):
            session[sessions.LAST_SEEN] = now
        return self.get_response(request)

    @staticmethod
    def _send_to(request, url, status=None):
        if request.headers.get("HX-Request"):
            response = HttpResponse(status=204)
            response["HX-Redirect"] = url
            return response
        if _is_script(request):
            return JsonResponse({"redirect": url}, status=status or 403)
        return redirect(url)


def _is_script(request):
    return bool(request.headers.get("X-Smpay-Fetch"))
