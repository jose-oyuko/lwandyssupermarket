from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import render


def home(request):
    return render(request, "home.html", {"version": settings.APP_VERSION})


@login_not_required
def healthz_full(request):
    """For the off-server monitor (GitHub Actions): the database answers and the sweep ran in
    the last few minutes. Not used by the deploy health check, which must pass before the
    sweep timer is installed."""
    from payments.watch import sweep_age_seconds

    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    age = sweep_age_seconds()
    ok = age is not None and age <= settings.SMPAY_SWEEP_STALE_SECONDS
    return JsonResponse({"status": "ok" if ok else "sweep_not_running",
                         "sweep_age_seconds": None if age is None else int(age),
                         "version": settings.APP_VERSION}, status=200 if ok else 503)


@login_not_required
def healthz(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"status": "ok", "version": settings.APP_VERSION})
