from django.conf import settings
from django.test import Client, TestCase

from accounts import sessions
from audit.models import AuditLog

from .helpers import PASSWORD, PIN, make_user, seconds_ago, set_session, sign_in

IDLE_PAST_LIMIT = settings.SMPAY_IDLE_LOCK_SECONDS + settings.SMPAY_IDLE_LOCK_GRACE_SECONDS + 1


class FirstLoginTests(TestCase):
    def test_temporary_password_must_be_changed_first(self):
        user = make_user(must_change_password=True, pin="")
        sign_in(self.client, user)
        self.assertRedirects(self.client.get("/"), "/account/password",
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.get("/account/pin"), "/account/password",
                             fetch_redirect_response=False)

    def change(self, new, old=PASSWORD):
        return self.client.post("/account/password", {
            "old_password": old, "new_password1": new, "new_password2": new})

    def test_password_rules(self):
        sign_in(self.client, make_user(must_change_password=True))
        self.assertContains(self.change("abc12"), "at least 6 characters")
        self.assertContains(self.change("password"), "too common")
        self.assertContains(self.change(PASSWORD), "different from the current one")
        self.assertRedirects(self.change("Kahawa-77"), "/", fetch_redirect_response=False)

    def test_six_characters_are_enough(self):
        user = make_user(must_change_password=True)
        sign_in(self.client, user)
        self.assertEqual(self.change("x7Kq2z").status_code, 302)

    def test_after_password_a_pin_is_required(self):
        user = make_user(must_change_password=True, pin="")
        sign_in(self.client, user)
        self.assertRedirects(self.change("Kahawa-77"), "/account/pin",
                             fetch_redirect_response=False)
        user.refresh_from_db()
        self.assertFalse(user.must_change_password)
        self.assertRedirects(self.client.get("/"), "/account/pin", fetch_redirect_response=False)

        bad = self.client.post("/account/pin", {"pin1": "1111", "pin2": "1111"})
        self.assertContains(bad, "same digit")
        mismatch = self.client.post("/account/pin", {"pin1": "2580", "pin2": "2581"})
        self.assertContains(mismatch, "do not match")
        self.client.post("/account/pin", {"pin1": "2580", "pin2": "2580"})
        user.refresh_from_db()
        self.assertTrue(user.check_pin("2580"))
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_changing_an_existing_pin_needs_the_password(self):
        user = make_user()
        sign_in(self.client, user)
        response = self.client.post("/account/pin",
                                    {"password": "wrong", "pin1": "3691", "pin2": "3691"})
        self.assertContains(response, "Wrong password")
        self.client.post("/account/pin", {"password": PASSWORD, "pin1": "3691", "pin2": "3691"})
        user.refresh_from_db()
        self.assertTrue(user.check_pin("3691"))

    def test_password_change_ends_other_sessions_but_keeps_this_one(self):
        user = make_user()
        other = Client()
        sign_in(self.client, user)
        sign_in(other, user)
        self.change("Kahawa-77")
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertRedirects(other.get("/"), "/login?next=/", fetch_redirect_response=False)


class ScreenLockTests(TestCase):
    def setUp(self):
        self.user = make_user()
        sign_in(self.client, self.user)

    def test_idle_session_locks(self):
        set_session(self.client, **{sessions.LAST_SEEN: seconds_ago(IDLE_PAST_LIMIT)})
        self.assertRedirects(self.client.get("/"), "/unlock?next=%2F",
                             fetch_redirect_response=False)

    def test_activity_keeps_it_open(self):
        set_session(self.client, **{sessions.LAST_SEEN: seconds_ago(60)})
        self.assertEqual(self.client.post("/activity", headers={"X-Smpay-Fetch": "1"}).status_code, 204)
        self.assertGreater(self.client.session[sessions.LAST_SEEN], seconds_ago(5))

    def test_background_requests_do_not_count_as_activity(self):
        old = seconds_ago(60)
        set_session(self.client, **{sessions.LAST_SEEN: old})
        self.client.get("/", headers={"X-Smpay-Background": "1"})
        self.assertEqual(self.client.session[sessions.LAST_SEEN], old)

    def test_page_lock_then_responses_by_request_type(self):
        self.assertEqual(self.client.post("/lock", headers={"X-Smpay-Fetch": "1"}).status_code, 204)
        self.assertRedirects(self.client.get("/"), "/unlock?next=%2F",
                             fetch_redirect_response=False)
        htmx = self.client.get("/", headers={"HX-Request": "true"})
        self.assertEqual((htmx.status_code, htmx["HX-Redirect"]), (204, "/unlock"))
        script = self.client.post("/activity", headers={"X-Smpay-Fetch": "1"})
        self.assertEqual(script.status_code, 401)
        self.assertEqual(script.json()["redirect"], "/unlock")

    def lock(self):
        set_session(self.client, **{sessions.LOCKED: True})

    def test_right_pin_unlocks_and_returns_to_the_page(self):
        self.lock()
        response = self.client.post("/unlock", {"pin": PIN, "next": "/users"})
        self.assertRedirects(response, "/users", fetch_redirect_response=False)
        self.assertFalse(self.client.session[sessions.LOCKED])
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_three_wrong_pins_end_the_session(self):
        self.lock()
        first = self.client.post("/unlock", {"pin": "0000"})
        self.assertContains(first, "2 tries left")
        self.client.post("/unlock", {"pin": "0000"})
        third = self.client.post("/unlock", {"pin": "0000"})
        self.assertRedirects(third, "/login", fetch_redirect_response=False)
        self.assertRedirects(self.client.get("/"), "/login?next=/", fetch_redirect_response=False)
        self.assertTrue(AuditLog.objects.filter(action="unlock_failed_logout").exists())

    def test_a_pin_is_not_a_login(self):
        anonymous = Client()
        response = anonymous.post("/unlock", {"pin": PIN})
        self.assertRedirects(response, "/login?next=/unlock", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", anonymous.session)

    def test_logout_still_works_while_locked(self):
        self.lock()
        self.client.post("/logout")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_unlock_page_when_not_locked_goes_home(self):
        self.assertRedirects(self.client.get("/unlock"), "/", fetch_redirect_response=False)

    def test_session_ends_after_twelve_hours(self):
        set_session(self.client, **{
            sessions.LOGIN_AT: seconds_ago(settings.SMPAY_SESSION_MAX_SECONDS + 1)})
        self.assertRedirects(self.client.get("/"), "/login", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
