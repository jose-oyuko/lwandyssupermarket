from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("payments/new", views.new_payment, name="new"),
    path("payments/stk", views.send_stk, name="stk"),
    path("payments/history", views.history, name="history"),
    path("payments/unresolved", views.unresolved, name="unresolved"),
    path("payments/<int:payment_id>", views.detail, name="detail"),
    path("payments/<int:payment_id>/panel", views.panel, name="panel"),
    path("payments/<int:payment_id>/status", views.status, name="status"),
    path("payments/<int:payment_id>/claim", views.claim, name="claim"),
    path("payments/<int:payment_id>/simulate", views.simulate, name="simulate"),
    path("payments/<int:payment_id>/check", views.check_now, name="check"),
    path("payments/<int:payment_id>/resolve", views.resolve, name="resolve"),
]
