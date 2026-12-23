from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.test import TestCase

from accounts.tests.helpers import make_admin, make_user, sign_in
from disputes import services as dispute_services
from disputes.models import Dispute
from payments.models import Flag, Payment, Source, Status
from payments.tests.helpers import ALL_FAKE, make_payment
from reports import services

NAIROBI = ZoneInfo("Africa/Nairobi")
DAY = date(2026, 12, 20)


def at(hour, minute=0, day=DAY):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NAIROBI)


def settle(payment, user, when, pos=None):
    Payment.objects.filter(pk=payment.pk).update(claimed_by=user, claimed_at=when,
                                                 pos_receipt_no=pos)
    payment.refresh_from_db()
    return payment


class Fixture(TestCase):
    def setUp(self):
        self.admin = make_admin()
        self.cashier = make_user()
        self.other = make_user("cashier2")
        phones = iter(f"2547000000{n:02d}" for n in range(1, 99))

        def paid(user=None, amount=100, source=Source.STK, when=at(10), **fields):
            fields.setdefault("phone", next(phones))
            return make_payment(user, status=Status.PAID, amount=amount, source=source,
                                created_at=when, paid_at=when, **fields)
        self.paid = paid


@ALL_FAKE
class ShiftTests(Fixture):
    def test_totals_for_the_cashiers_day(self):
        push = settle(self.paid(self.cashier, 500, when=at(9)), self.cashier, at(9, 5), "POS-1")
        manual = settle(self.paid(None, 200, Source.MANUAL, when=at(11)), self.cashier, at(11, 2))
        # 01:30 Kenyan time is the same day, though it is the previous day in UTC.
        early = settle(self.paid(self.cashier, 50, when=at(1)), self.cashier, at(1, 30), "POS-3")
        settle(self.paid(self.cashier, 999, when=at(23, day=DAY - timedelta(days=1))),
               self.cashier, at(23, 30, day=DAY - timedelta(days=1)), "POS-0")  # day before
        settle(self.paid(self.other, 700), self.other, at(10), "POS-9")  # someone else

        report = services.shift(self.cashier, DAY)
        self.assertEqual(report["settled"], {"count": 3, "total": 750})
        self.assertEqual(report["settled_pushes"], {"count": 2, "total": 550})
        self.assertEqual(report["settled_manual"], {"count": 1, "total": 200})
        self.assertEqual(report["without_pos"], 1)
        self.assertEqual(list(report["settled_rows"]), [early, push, manual])

    def test_merged_copy_never_counted(self):
        push = settle(self.paid(self.cashier, 500), self.cashier, at(10, 1), "POS-1")
        make_payment(None, source=Source.MANUAL, status=Status.PAID, amount=500, phone="",
                     receipt=None, flag=Flag.MERGED, merged_into=push, created_at=at(10))
        self.assertEqual(services.shift(self.cashier, DAY)["settled"]["total"], 500)
        self.assertEqual(services.daily(DAY)["paid"]["total"], 500)

    def test_paid_pushes_still_to_settle_from_any_day(self):
        waiting = self.paid(self.cashier, 300, when=at(10, day=DAY - timedelta(days=2)))
        self.assertEqual(list(services.shift(self.cashier, DAY)["to_settle"]), [waiting])

    def test_cashier_sees_own_shift_only(self):
        sign_in(self.client, self.cashier)
        self.assertEqual(self.client.get("/reports/shift").status_code, 200)
        response = self.client.get("/reports/shift", {"cashier": self.other.pk})
        self.assertEqual(response.status_code, 404)

    def test_admin_picks_a_cashier(self):
        settle(self.paid(self.other, 700), self.other, at(10), "POS-9")
        sign_in(self.client, self.admin)
        page = self.client.get("/reports/shift", {"cashier": self.other.pk, "day": "2026-12-20"})
        self.assertEqual(page.context["report"]["user"], self.other)
        self.assertEqual(page.context["report"]["settled"]["total"], 700)


@ALL_FAKE
class DailyReportTests(Fixture):
    def test_report_lists_what_needs_attention(self):
        settle(self.paid(self.cashier, 500), self.cashier, at(10, 1), "POS-7")
        settle(self.paid(self.other, 250), self.other, at(10, 2), "POS-7")  # split payment
        no_pos = settle(self.paid(self.cashier, 80), self.cashier, at(12))
        unsettled = self.paid(None, 120, Source.MANUAL)
        mismatch = make_payment(self.cashier, status=Status.UNCONFIRMED, amount=90,
                                flag=Flag.AMOUNT_MISMATCH, reported_amount=900,
                                created_at=at(13), phone="254700000077")

        report = services.daily(DAY)
        self.assertEqual(report["paid"], {"count": 4, "total": 950})
        self.assertEqual(report["paid_settled"], {"count": 3, "total": 830})
        self.assertEqual(list(report["without_pos"]), [no_pos])
        self.assertEqual([r["pos_receipt_no"] for r in report["repeated_pos"]], ["POS-7"])
        self.assertEqual(report["repeated_pos"][0]["total"], 750)
        self.assertIn(unsettled, list(report["unclaimed"]))
        self.assertEqual(list(report["mismatches"]), [mismatch])
        self.assertEqual(report["unresolved"], 1)
        by_cashier = {row["claimed_by__username"]: row for row in report["per_cashier"]}
        self.assertEqual((by_cashier["cashier1"]["total"], by_cashier["cashier1"]["without_pos"]),
                         (580, 1))

    def test_self_decided_dispute_flagged(self):
        payment = settle(self.paid(self.admin, 500), self.admin, at(10), "POS-1")
        dispute = dispute_services.raise_dispute(payment_id=payment.pk, user=self.admin,
                                                 reason="my own mistake")
        dispute = dispute_services.decide(dispute_id=dispute.pk, admin=self.admin,
                                          decision=Dispute.Decision.REJECTED, note="was fine")
        Dispute.objects.filter(pk=dispute.pk).update(resolved_at=at(15))
        report = services.daily(DAY)
        self.assertEqual(list(report["self_decided"]), [dispute])
        self.assertTrue(report["single_admin"])

    def test_admin_only(self):
        sign_in(self.client, self.cashier)
        self.assertEqual(self.client.get("/reports/daily").status_code, 403)
        sign_in(self.client, self.admin)
        page = self.client.get("/reports/daily", {"day": "2026-12-20"})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["report"]["day"], DAY)
