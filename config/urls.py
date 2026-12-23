from django.urls import include, path

from core import views

urlpatterns = [
    path("", views.home, name="home"),
    path("healthz", views.healthz, name="healthz"),
    path("healthz/full", views.healthz_full, name="healthz_full"),
    path("", include("accounts.urls")),
    path("", include("audit.urls")),
    path("", include("payments.urls")),
    path("", include("disputes.urls")),
    path("", include("reports.urls")),
]
