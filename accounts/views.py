import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from audit.service import record
from core.ratelimit import limit

from . import services, sessions
from .forms import LoginForm, PasswordChangeForm, PinSetForm, UnlockForm, UserCreateForm
from .models import User
from .permissions import admin_required


def _safe_next(request, fallback="home"):
    target = request.POST.get("next") or request.GET.get("next")
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return fallback


@login_not_required
@limit("login", rate=20, per=600, by="ip")  # on top of the 5-failure account lockout
@sensitive_post_parameters("password")
@never_cache
@require_http_methods(["GET", "POST"])
def login_view(request):
    if request.user.is_authenticated:
        return redirect("home")
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user, error = services.attempt_login(
            request, form.cleaned_data["username"], form.cleaned_data["password"]
        )
        if user is not None:
            login(request, user)
            sessions.start(request)
            record("login", actor=user, obj=user, request=request)
            return redirect(_safe_next(request))
        form.add_error(None, error)
    return render(request, "accounts/login.html", {"form": form, "next": _safe_next(request, "")})


@require_POST
def logout_view(request):
    record("logout", actor=request.user, obj=request.user, request=request)
    logout(request)
    return redirect("accounts:login")


@sensitive_post_parameters()
@never_cache
@require_http_methods(["GET", "POST"])
def password_change(request):
    user = request.user
    form = PasswordChangeForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        user.must_change_password = False
        user.save()
        update_session_auth_hash(request, user)  # keeps this session, ends the others
        record("password_changed", actor=user, obj=user, request=request)
        messages.success(request, "Password changed.")
        return redirect("accounts:pin" if not user.has_pin else "home")
    return render(request, "accounts/password_change.html", {"form": form})


@sensitive_post_parameters()
@never_cache
@require_http_methods(["GET", "POST"])
def pin_view(request):
    user = request.user
    had_pin = user.has_pin
    form = PinSetForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user.set_pin(form.cleaned_data["pin1"])
        user.save(update_fields=["pin_hash"])
        record("pin_changed" if had_pin else "pin_set", actor=user, obj=user, request=request)
        messages.success(request, "PIN saved. It unlocks the screen after 2 idle minutes.")
        return redirect("home")
    return render(request, "accounts/pin.html", {"form": form, "had_pin": had_pin})


@require_POST
def lock_view(request):
    """Called by the page after 2 idle minutes."""
    request.session[sessions.LOCKED] = True
    return HttpResponse(status=204)


@require_POST
def activity_view(request):
    """Called by the page while the user is active; the middleware refreshes last-seen."""
    return HttpResponse(status=204)


@limit("unlock", rate=10, per=300)
@sensitive_post_parameters("pin")
@never_cache
@require_http_methods(["GET", "POST"])
def unlock_view(request):
    session = request.session
    if not session.get(sessions.LOCKED):
        return redirect(_safe_next(request))
    user = request.user
    if not user.has_pin:
        logout(request)
        messages.info(request, "Please log in with your password.")
        return redirect("accounts:login")

    form = UnlockForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if user.check_pin(form.cleaned_data["pin"]):
            session[sessions.LOCKED] = False
            session[sessions.PIN_FAILURES] = 0
            session[sessions.LAST_SEEN] = time.time()
            record("unlock", actor=user, obj=user, request=request)
            return redirect(_safe_next(request))
        failures = session.get(sessions.PIN_FAILURES, 0) + 1
        session[sessions.PIN_FAILURES] = failures
        left = settings.SMPAY_PIN_MAX_FAILURES - failures
        if left <= 0:
            record("unlock_failed_logout", actor=user, obj=user, request=request)
            logout(request)
            messages.error(request, "Too many wrong PINs. Log in with your password.")
            return redirect("accounts:login")
        record("unlock_failed", actor=user, obj=user, request=request, after={"tries_left": left})
        form.add_error("pin", f"Wrong PIN. {left} {'try' if left == 1 else 'tries'} left.")
    return render(request, "accounts/unlock.html", {"form": form, "next": _safe_next(request, "")})


# --- Admin: users -----------------------------------------------------------------


@admin_required
@require_GET
def user_list(request):
    users = User.objects.order_by("-is_active", "role", "username")
    return render(request, "accounts/user_list.html", {"users": users, "form": UserCreateForm()})


@admin_required
@never_cache
@require_POST
def user_create(request):
    form = UserCreateForm(request.POST)
    if not form.is_valid():
        users = User.objects.order_by("-is_active", "role", "username")
        return render(request, "accounts/user_list.html", {"users": users, "form": form}, status=400)
    user, password = services.create_user(actor=request.user, request=request, **form.cleaned_data)
    return render(request, "accounts/temp_password.html",
                  {"subject": user, "password": password, "created": True})


@admin_required
@require_POST
def user_set_active(request, user_id, active):
    user = get_object_or_404(User, pk=user_id)
    if not active and user.pk == request.user.pk:
        messages.error(request, "You cannot disable your own account.")
    elif not active and services.is_last_active_admin(user):
        messages.error(request, "This is the only active admin. Add another admin first.")
    elif user.is_active != active:
        services.set_active(actor=request.user, user=user, active=active, request=request)
        messages.success(request, f"{user.username} {'enabled' if active else 'disabled'}.")
    return redirect("accounts:user_list")


@admin_required
@never_cache
@require_POST
def user_reset(request, user_id):
    user = get_object_or_404(User, pk=user_id)
    if user.pk == request.user.pk:
        messages.error(request, "Change your own password from your account page instead.")
        return redirect("accounts:user_list")
    password = services.reset_credentials(actor=request.user, user=user, request=request)
    return render(request, "accounts/temp_password.html",
                  {"subject": user, "password": password, "created": False})
