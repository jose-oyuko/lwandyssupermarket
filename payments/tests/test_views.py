import uuid

from django.test import TestCase, override_settings

from accounts.tests.helpers import make_admin, make_user, sign_in
from payments.models import Payment, Status

from .helpers import ALL_FAKE, make_payment


@ALL_FAKE
class NewPaymentTests(TestCase):
    def setUp(self):
        self.user = make_user()
        sign_in(self.client, self.user)

    def send(self, **data):
        return self.client.post("/payments/stk", {
            "amount": "1250", "phone": "0712 345 678", "channel": "kcb",
            "form_token": str(uuid.uuid4()), **data})

    def test_form_shows_channel_picker_with_kcb_first(self):
        page = self.client.get("/payments/new").content.decode()
        self.assertIn('<select name="channel"', page)
        self.assertLess(page.index('value="kcb"'), page.index('value="mpesa_paybill"'))

    @override_settings(FAKE_CHANNELS=["kcb"])
    def test_no_picker_with_one_channel(self):
        self.assertNotContains(self.client.get("/payments/new"), "<select")

    def test_send_then_status_page(self):
        response = self.send()
        payment = Payment.objects.get()
        self.assertRedirects(response, f"/payments/{payment.pk}", fetch_redirect_response=False)
        self.assertEqual((payment.amount, payment.phone, payment.status),
                         (1250, "254712345678", Status.PENDING))
        page = self.client.get(f"/payments/{payment.pk}")
        self.assertContains(page, "KES 1,250")
        self.assertContains(page, "07*****678")
        self.assertNotContains(page, "254712345678")

    def test_double_tap_on_send(self):
        token = str(uuid.uuid4())
        first = self.send(form_token=token)
        second = self.send(form_token=token)
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(first["Location"], second["Location"])

    def test_bad_input(self):
        self.assertContains(self.send(amount="0"), "greater than or equal to 1", status_code=400)
        self.assertContains(self.send(amount="12.5"), "whole number", status_code=400)
        self.assertContains(self.send(phone="12345"), "Safaricom or Airtel", status_code=400)
        self.assertContains(self.send(amount="250001"), "less than or equal to 250000",
                            status_code=400)
        self.assertFalse(Payment.objects.exists())

    def test_busy_phone_explained(self):
        self.send()
        response = self.send()
        self.assertContains(response, "still waiting", status_code=409)
        self.assertEqual(Payment.objects.count(), 1)

    def test_test_mode_banner(self):
        self.assertContains(self.client.get("/"), "TEST MODE")


@override_settings(PAYMENT_PROVIDER_MODE="sandbox", CALLBACK_SECRET="s3cret")
class MissingChannelSettingsTests(TestCase):
    def test_no_channel_without_settings(self):
        sign_in(self.client, make_user())
        page = self.client.get("/payments/new")
        self.assertContains(page, "No payment channel is set up")
        self.assertNotContains(page, "TEST MODE")
        response = self.client.post("/payments/stk", {
            "amount": "10", "phone": "0712345678", "channel": "kcb", "form_token": str(uuid.uuid4())})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.exists())

    def test_partial_settings_do_not_enable_a_channel(self):
        from payments import channels
        with self.settings(PAYMENT_CHANNEL_SETTINGS={"KCB_CONSUMER_KEY": "k"}):
            self.assertEqual(channels.enabled_channels(), [])

    def test_simulate_is_not_available_outside_test_mode(self):
        user = make_user()
        payment = make_payment(user)
        sign_in(self.client, user)
        self.assertEqual(self.client.post(f"/payments/{payment.pk}/simulate",
                                          {"outcome": "paid"}).status_code, 404)


@ALL_FAKE
class OwnershipTests(TestCase):
    def setUp(self):
        self.owner = make_user()
        self.other = make_user("cashier2")
        self.payment = make_payment(self.owner, status=Status.PAID)

    def test_other_cashier_cannot_see_or_touch_it(self):
        sign_in(self.client, self.other)
        base = f"/payments/{self.payment.pk}"
        for method, url in [("get", base), ("get", base + "/status"), ("get", base + "/panel"),
                            ("post", base + "/claim"), ("post", base + "/simulate")]:
            with self.subTest(url=url):
                self.assertEqual(getattr(self.client, method)(url).status_code, 404)
        self.payment.refresh_from_db()
        self.assertFalse(self.payment.is_claimed)

    def test_admin_can_see_but_not_claim_a_reserved_payment(self):
        sign_in(self.client, make_admin())
        self.assertEqual(self.client.get(f"/payments/{self.payment.pk}").status_code, 200)
        self.client.post(f"/payments/{self.payment.pk}/claim")
        self.payment.refresh_from_db()
        self.assertFalse(self.payment.is_claimed)

    def test_owner_settles_with_optional_receipt(self):
        sign_in(self.client, self.owner)
        page = self.client.get(f"/payments/{self.payment.pk}")
        self.assertContains(page, "Settle")
        self.client.post(f"/payments/{self.payment.pk}/claim", {"pos_receipt_no": " 7781 "})
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.claimed_by, self.payment.pos_receipt_no), (self.owner, "7781"))
        again = self.client.post(f"/payments/{self.payment.pk}/claim", follow=True)
        self.assertContains(again, "already settled")

    def test_status_endpoint_for_polling(self):
        sign_in(self.client, self.owner)
        data = self.client.get(f"/payments/{self.payment.pk}/status",
                               headers={"X-Smpay-Background": "1"}).json()
        self.assertEqual(data, {"id": self.payment.pk, "status": "PAID", "claimed": False})

    def test_history_is_own_for_cashiers_and_all_for_admins(self):
        make_payment(self.other, status=Status.PAID, amount=777, phone="254700000002")
        sign_in(self.client, self.owner)
        mine = self.client.get("/payments/history")
        self.assertContains(mine, "KES 500")
        self.assertNotContains(mine, "KES 777")
        sign_in(self.client, make_admin())
        everyone = self.client.get("/payments/history")
        self.assertContains(everyone, "KES 500")
        self.assertContains(everyone, "KES 777")

    def test_history_search(self):
        make_payment(self.owner, status=Status.PAID, amount=777, phone="254700000002",
                     pos_receipt_no="POS-55")
        sign_in(self.client, self.owner)
        by_amount = self.client.get("/payments/history", {"q": "777"})
        self.assertContains(by_amount, "KES 777")
        self.assertNotContains(by_amount, "KES 500")
        by_receipt = self.client.get("/payments/history", {"q": self.payment.receipt})
        self.assertContains(by_receipt, "KES 500")
        self.assertNotContains(by_receipt, "KES 777")
        self.assertContains(self.client.get("/payments/history", {"q": "pos-55"}), "KES 777")


@ALL_FAKE
class SimulateTests(TestCase):
    def test_whole_flow_with_the_fake_customer(self):
        user = make_user()
        sign_in(self.client, user)
        self.client.post("/payments/stk", {"amount": "300", "phone": "0712345678",
                                           "channel": "kcb", "form_token": str(uuid.uuid4())})
        payment = Payment.objects.get()
        panel = self.client.post(f"/payments/{payment.pk}/simulate", {"outcome": "paid"},
                                 headers={"HX-Request": "true"})
        self.assertContains(panel, "Settle")
        self.client.post(f"/payments/{payment.pk}/claim")
        payment.refresh_from_db()
        self.assertEqual((payment.status, payment.claimed_by), (Status.PAID, user))
        self.assertTrue(payment.callbacks.exists())  # went through the callback pipeline
