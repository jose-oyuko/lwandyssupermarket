from django.urls import path

from . import hooks, views

app_name = "payments"

urlpatterns = [
    path("payments/new", views.new_payment, name="new"),
    path("payments/stk", views.send_stk, name="stk"),
    path("payments/history", views.history, name="history"),
    path("payments/unresolved", views.unresolved, name="unresolved"),
    path("payments/unclaimed", views.unclaimed, name="unclaimed"),
    path("payments/unclaimed/rows", views.unclaimed_rows, name="unclaimed_rows"),
    path("payments/simulate-notice", views.simulate_notice, name="simulate_notice"),
    path("payments/<int:payment_id>/hold", views.decide_hold, name="hold"),
    path("payments/<int:payment_id>", views.detail, name="detail"),
    path("payments/<int:payment_id>/panel", views.panel, name="panel"),
    path("payments/<int:payment_id>/status", views.status, name="status"),
    path("payments/<int:payment_id>/claim", views.claim, name="claim"),
    path("payments/<int:payment_id>/simulate", views.simulate, name="simulate"),
    path("payments/<int:payment_id>/check", views.check_now, name="check"),
    path("payments/<int:payment_id>/resolve", views.resolve, name="resolve"),
    # Callbacks (7.4): no provider names in the URLs.
    path("hooks/<str:secret>/d/stk", hooks.daraja_stk, name="hook_d_stk"),
    path("hooks/<str:secret>/d/c2b", hooks.daraja_c2b, name="hook_d_c2b"),
    path("hooks/<str:secret>/d/c2b/v", hooks.daraja_c2b_validation, name="hook_d_c2b_validation"),
    path("hooks/<str:secret>/d/pull", hooks.daraja_pull, name="hook_d_pull"),
]
