from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login", views.login_view, name="login"),
    path("logout", views.logout_view, name="logout"),
    path("unlock", views.unlock_view, name="unlock"),
    path("lock", views.lock_view, name="lock"),
    path("activity", views.activity_view, name="activity"),
    path("account/password", views.password_change, name="password_change"),
    path("account/pin", views.pin_view, name="pin"),
    path("users", views.user_list, name="user_list"),
    path("users/new", views.user_create, name="user_create"),
    path("users/<int:user_id>/disable", views.user_set_active, {"active": False}, name="user_disable"),
    path("users/<int:user_id>/enable", views.user_set_active, {"active": True}, name="user_enable"),
    path("users/<int:user_id>/reset", views.user_reset, name="user_reset"),
]
