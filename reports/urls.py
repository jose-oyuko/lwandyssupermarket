from django.urls import path

from . import views

app_name = "reports"

urlpatterns = [
    path("reports/shift", views.shift, name="shift"),
    path("reports/daily", views.daily, name="daily"),
]
