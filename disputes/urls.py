from django.urls import path

from . import views

app_name = "disputes"

urlpatterns = [
    path("payments/<int:payment_id>/dispute", views.raise_dispute, name="raise"),
    path("disputes", views.dispute_list, name="list"),
    path("disputes/<int:dispute_id>", views.detail, name="detail"),
    path("disputes/<int:dispute_id>/resolve", views.resolve, name="resolve"),
]
