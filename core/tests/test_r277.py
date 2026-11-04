"""Tests: lite books (core/lite_books.py), the Money summary page, and the Ninety receive/spent measures."""
# ruff: noqa
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .. import lite_books, ninety_measures as nm
from ..models import (Contact, Employee, Invoice, InvoiceLine, Job, MaterialOrder, MaterialOrderLine, Payment, Property, StageDefinition,
                      Subcontractor, SubPayment, SubWorkOrder, Supplier, TimeEntry)

TODAY = date(2026, 11, 4)


def aware(d, h=12):
    return timezone.make_aware(datetime(d.year, d.month, d.day, h))


class LiteBooksTests(TestCase):
    def setUp(self):
        self.boss = get_user_model().objects.create_superuser("lbboss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        c = Contact.objects.create(name="Pat Doe", phone="5015550101")
        site = Property.objects.create(contact=c, address="1 Oak St", city="Conway", state="AR", zip_code="72032")
        stage = StageDefinition.objects.first() or StageDefinition.objects.create(label="Lead", key="lead", sort_order=1)
        self.job = Job.objects.create(site=site, primary_contact=c, stage=stage, job_type="repair")
        self.inv = Invoice.objects.create(job=self.job, status="sent", sent_at=aware(date(2026, 10, 3)), due_date=date(2026, 10, 20))
        InvoiceLine.objects.create(invoice=self.inv, description="Roof", quantity=1, unit_price_cents=100000)
        Payment.objects.create(invoice=self.inv, method="card", amount_cents=40000, received_at=date(2026, 10, 10))
        Payment.objects.create(invoice=self.inv, method="check", amount_cents=-5000, received_at=date(2026, 11, 2))
        sup = Supplier.objects.create(name="ABC")
        o = MaterialOrder.objects.create(job=self.job, supplier=sup, status="placed", placed_at=aware(date(2026, 10, 5)))
        MaterialOrderLine.objects.create(order=o, description="Shingles", quantity=Decimal("10"), unit_cost_cents=1000)
        d = MaterialOrder.objects.create(job=self.job, supplier=sup, status="draft", placed_at=aware(date(2026, 10, 5)))
        MaterialOrderLine.objects.create(order=d, description="Draft", quantity=Decimal("1"), unit_cost_cents=99999)
        sub = Subcontractor.objects.create(company="Sub Co")
        wo = SubWorkOrder.objects.create(job=self.job, subcontractor=sub, scope="Tear-off", agreed_squares=Decimal("10"), rate_per_square_cents=1000)
        SubPayment.objects.create(work_order=wo, kind="draw", amount_cents=7000, paid_at=date(2026, 10, 12))
        SubPayment.objects.create(work_order=wo, kind="chargeback", amount_cents=1000, paid_at=date(2026, 10, 13))

    def test_month_numbers(self):
        r = lite_books.build("ytd", TODAY)
        by = {m["month"]: m for m in r["rows"]}
        self.assertEqual(by["2026-10"]["received"], 40000)
        self.assertEqual(by["2026-10"]["billed"], 100000)
        self.assertEqual(by["2026-10"]["materials"], 10000)      # draft order left out
        self.assertEqual(by["2026-10"]["subs"], 6000)            # draw minus chargeback
        self.assertEqual(by["2026-10"]["net"], 40000 - 16000)
        self.assertEqual(by["2026-11"]["refunds"], -5000)
        self.assertEqual(r["total"]["received"], 40000)
        self.assertEqual(r["total"]["net"], 40000 - 5000 - 16000)

    def test_by_type_and_method(self):
        r = lite_books.build("ytd", TODAY)
        self.assertEqual(r["by_type"][0]["name"], "Repair")
        self.assertEqual(r["by_type"][0]["cost"], 16000)
        self.assertEqual({x["name"] for x in r["by_method"]}, {"Card", "Check"})

    def test_owed_and_aging(self):
        r = lite_books.build("ytd", TODAY)
        self.assertEqual(r["owed"], 100000 - 40000 + 5000)
        self.assertEqual(r["overdue"], r["owed"])                # due Oct 20, today Nov 4: 15 days late
        self.assertEqual(r["aging"][0]["count"], 1)

    def test_unknown_period_falls_back(self):
        self.assertEqual(lite_books.build("nonsense", TODAY)["name"], "ytd")

    def test_page_csv_and_permission(self):
        resp = self.client.get(reverse("money_summary"))
        self.assertContains(resp, "Money summary")
        self.assertContains(resp, "Pat Doe")
        csv_resp = self.client.get(reverse("money_summary") + "?format=csv")
        self.assertEqual(csv_resp["Content-Type"].split(";")[0], "text/csv")
        self.assertIn("Total", csv_resp.content.decode().replace("TOTAL", "Total"))
        nobody = get_user_model().objects.create_user("lbnone", "n@x.com", "pw", is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.client.get(reverse("money_summary")).status_code, 403)

    def test_ninety_measures_work_without_ledger(self):
        self.assertIn("received", nm.MEASURES)
        self.assertEqual(nm.received(date(2026, 10, 5), date(2026, 10, 11)), Decimal("400.00"))
        self.assertEqual(nm.spent(date(2026, 10, 5), date(2026, 10, 11)), Decimal("100.00") + Decimal("0"))
        self.assertEqual(nm.spent(date(2026, 10, 12), date(2026, 10, 18)), Decimal("60.00"))
