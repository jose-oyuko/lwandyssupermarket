from django.conf import settings


def session_settings(request):
    return {"idle_lock_seconds": settings.SMPAY_IDLE_LOCK_SECONDS}
