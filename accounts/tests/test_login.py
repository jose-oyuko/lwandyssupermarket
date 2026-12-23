from datetime import timedelta

from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from accounts import services, sessions
from accounts.models import User
from audit.models import AuditLog

from .helpers import PASSWORD, make_user


class LoginTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def login(self, password=PASSWORD, username="cashier1", **extra):
        return self.client.post("/login", {"username": username, "password": password, **extra})

    def test_pages_need_a_login(self):
        self.assertRedirects(self.client.get("/"), "/login?next=/", fetch_redirect_response=False)
        self.assertRedirects(self.client.get("/users"), "/login?next=/users",
                             fetch_redirect_response=False)

    def test_success_starts_a_session_and_is_audited(self):
        response = self.login()
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertIn(sessions.LOGIN_AT, self.client.session)
        self.assertTrue(AuditLog.objects.filter(action="login", actor=self.user).exists())

    def test_wrong_password_and_unknown_user_get_the_same_message(self):
        wrong = self.login("nope-nope")
        unknown = self.login(username="ghost")
        self.assertContains(wrong, services.WRONG_LOGIN)
        self.assertContains(unknown, services.WRONG_LOGIN)
        self.user.refresh_from_db()
        self.assertEqual(self.user.failed_attempts, 1)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_five_failures_lock_the_account_even_against_the_right_password(self):
        for _ in range(settings.SMPAY_LOGIN_MAX_FAILURES):
            self.login("nope-nope")
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_locked())
        response = self.login()
        self.assertContains(response, services.LOCKED_OUT)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(AuditLog.objects.filter(action="account_locked").exists())

    def test_lock_expires(self):
        User.objects.filter(pk=self.user.pk).update(
            locked_until=timezone.now() - timedelta(seconds=1), failed_attempts=0)
        self.assertRedirects(self.login(), "/", fetch_redirect_response=False)

    def test_success_resets_the_failure_count(self):
        self.login("nope-nope")
        self.login("nope-nope")
        self.login()
        self.user.refresh_from_db()
        self.assertEqual(self.user.failed_attempts, 0)

    def test_disabled_user_cannot_log_in(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertContains(self.login(), services.WRONG_LOGIN)

    def test_next_cannot_point_to_another_site(self):
        response = self.login(next="https://evil.example/")
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_logout_needs_post_and_ends_the_session(self):
        self.login()
        self.assertEqual(self.client.get("/logout").status_code, 405)
        self.client.post("/logout")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_cookie_settings(self):
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertTrue(settings.CSRF_COOKIE_HTTPONLY)
        self.assertEqual(settings.SESSION_COOKIE_SAMESITE, "Lax")
        self.assertEqual(settings.SESSION_COOKIE_AGE, 12 * 60 * 60)
