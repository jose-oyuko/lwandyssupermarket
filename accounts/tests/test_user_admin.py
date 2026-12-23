import re
from datetime import timedelta
from io import StringIO

from django.core.management import CommandError, call_command
from django.test import Client, TestCase
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog

from .helpers import PASSWORD, make_admin, make_user, sign_in


def temp_password_from(response):
    return re.search(r'class="secret">([^<]+)<', response.content.decode()).group(1)


class RoleTests(TestCase):
    def test_cashier_is_refused_every_admin_page(self):
        cashier = make_user()
        target = make_user("cashier2")
        sign_in(self.client, cashier)
        for method, url in [
            ("get", "/users"),
            ("post", "/users/new"),
            ("post", f"/users/{target.pk}/disable"),
            ("post", f"/users/{target.pk}/enable"),
            ("post", f"/users/{target.pk}/reset"),
            ("get", "/audit"),
        ]:
            with self.subTest(url=url):
                self.assertEqual(getattr(self.client, method)(url).status_code, 403)
        target.refresh_from_db()
        self.assertTrue(target.is_active)

    def test_admin_sees_admin_pages(self):
        sign_in(self.client, make_admin())
        self.assertEqual(self.client.get("/users").status_code, 200)
        self.assertEqual(self.client.get("/audit").status_code, 200)


class UserManagementTests(TestCase):
    def setUp(self):
        self.admin = make_admin()
        sign_in(self.client, self.admin)

    def test_create_user_shows_a_temporary_password_once(self):
        response = self.client.post("/users/new",
                                    {"username": "wanjiru", "first_name": "Wanjiru", "role": "cashier"})
        password = temp_password_from(response)
        user = User.objects.get(username="wanjiru")
        self.assertTrue(user.must_change_password)
        self.assertEqual(user.role, "cashier")
        self.assertTrue(user.check_password(password))
        self.assertEqual(response["Cache-Control"].count("no-store"), 1)
        self.assertTrue(AuditLog.objects.filter(action="user_created", actor=self.admin).exists())

        newcomer = Client()
        newcomer.post("/login", {"username": "wanjiru", "password": password})
        self.assertRedirects(newcomer.get("/"), "/account/password", fetch_redirect_response=False)

    def test_usernames_are_unique_ignoring_case(self):
        make_user("Otieno")
        response = self.client.post("/users/new", {"username": "otieno", "role": "cashier"})
        self.assertContains(response, "taken", status_code=400)

    def test_disabled_user_loses_access_at_once(self):
        cashier = make_user()
        their_phone = Client()
        sign_in(their_phone, cashier)
        self.assertEqual(their_phone.get("/").status_code, 200)

        self.client.post(f"/users/{cashier.pk}/disable")

        self.assertRedirects(their_phone.get("/"), "/login?next=/", fetch_redirect_response=False)
        again = Client().post("/login", {"username": cashier.username, "password": PASSWORD})
        self.assertEqual(again.status_code, 200)  # form shown again, not logged in
        log = AuditLog.objects.get(action="user_disabled")
        self.assertEqual(log.after, {"is_active": False, "sessions_ended": 1})

    def test_enable_again(self):
        cashier = make_user(is_active=False)
        self.client.post(f"/users/{cashier.pk}/enable")
        cashier.refresh_from_db()
        self.assertTrue(cashier.is_active)

    def test_admin_cannot_disable_or_reset_themselves(self):
        self.client.post(f"/users/{self.admin.pk}/disable")
        self.client.post(f"/users/{self.admin.pk}/reset")
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertTrue(self.admin.check_password(PASSWORD))

    def test_reset_ends_sessions_and_clears_pin_and_lock(self):
        cashier = make_user(failed_attempts=3, locked_until=timezone.now() + timedelta(minutes=10))
        their_phone = Client()
        sign_in(their_phone, cashier)

        password = temp_password_from(self.client.post(f"/users/{cashier.pk}/reset"))

        self.assertRedirects(their_phone.get("/"), "/login?next=/", fetch_redirect_response=False)
        cashier.refresh_from_db()
        self.assertTrue(cashier.check_password(password))
        self.assertTrue(cashier.must_change_password)
        self.assertFalse(cashier.has_pin)
        self.assertFalse(cashier.is_locked())
        self.assertEqual(cashier.failed_attempts, 0)

    def test_users_are_never_deleted(self):
        with self.assertRaises(PermissionError):
            make_user().delete()


class CreateAdminCommandTests(TestCase):
    def run_command(self, *args):
        out = StringIO()
        call_command("create_admin", *args, stdout=out)
        return re.search(r"Temporary password: (\S+)", out.getvalue()).group(1)

    def test_creates_an_admin_with_a_temporary_password(self):
        password = self.run_command("owner", "--name", "Owner")
        admin = User.objects.get(username="owner")
        self.assertTrue(admin.is_admin)
        self.assertTrue(admin.must_change_password)
        self.assertTrue(admin.check_password(password))

    def test_refuses_an_existing_username(self):
        make_user("owner")
        with self.assertRaises(CommandError):
            self.run_command("owner")

    def test_reset_recovers_a_locked_out_admin(self):
        admin = make_admin("owner", is_active=False, locked_until=timezone.now() + timedelta(hours=1))
        password = self.run_command("owner", "--reset")
        admin.refresh_from_db()
        self.assertTrue(admin.is_active)
        self.assertFalse(admin.is_locked())
        self.assertTrue(admin.check_password(password))

    def test_reset_refuses_a_cashier(self):
        make_user("cashier1")
        with self.assertRaises(CommandError):
            self.run_command("cashier1", "--reset")
