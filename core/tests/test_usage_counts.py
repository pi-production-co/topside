"""Tests: `manage.py usage_counts`, the totals-only usage report (r370)."""
from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.utils import timezone

from core import usage_counts
from core.models import CreditMemo, Invoice, Job, Payment, QbdPush
from core.tests.common import PipelineTestBase


class UsageCountsTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.retail = self.job("lead", name="Pat Customer", address="12 Oak St")
        self.ins = self.job("lead", name="Rivera Household", address="9 Secret Ln", job_type="insurance")
        self.dep = Invoice.objects.create(job=self.retail, kind="deposit", status="sent")
        self.supp = Invoice.objects.create(job=self.ins, kind="supplement", status="draft", tax_rate=Decimal("0.0800"))
        old = Invoice.objects.create(job=self.ins, kind="depreciation", status="sent")
        Invoice.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=400))      # more than a year ago
        today = timezone.localdate()
        Payment.objects.create(invoice=self.dep, method="check", amount_cents=50000, received_at=today)
        Payment.objects.create(invoice=self.dep, method="check", amount_cents=-10000, received_at=today - timedelta(days=500))
        CreditMemo.objects.create(invoice=self.dep, issued_on=today, reason="Goodwill for the delay", amount_cents=2500)
        QbdPush.objects.create(invoice=self.dep, outcome="posted")

    def rows(self):
        return {title: {label.strip(): (total, recent) for label, total, recent in rows} for title, rows in usage_counts.build()}

    def test_totals_and_the_last_twelve_months(self):
        r = self.rows()
        self.assertEqual(r["Jobs"]["All jobs"], (2, 2))
        self.assertEqual((r["Jobs"]["type: Re-roof"], r["Jobs"]["type: Insurance"]), ((1, 1), (1, 1)))
        self.assertEqual(r["Invoices"]["All invoices"], (3, 2))
        self.assertEqual(r["Invoices"]["kind: Depreciation release"], (1, 0))          # made over a year ago
        self.assertEqual(r["Invoices"]["kind: Supplement"], (1, 1))
        self.assertNotIn("kind: Final", r["Invoices"])                                   # kinds with none are left out
        self.assertEqual(r["Invoices"]["with sales tax"], (1, 1))
        self.assertEqual(r["Payments"]["refunds (money back out)"], (1, 0))              # by the day it was received
        self.assertEqual(r["Payments"]["method: Check"], (2, 1))
        self.assertEqual(r["Credit memos"]["All credit memos"], (1, 1))
        self.assertEqual(r["Sent to QuickBooks Desktop"]["Invoices"], (1, 1))

    def test_the_command_prints_only_totals(self):
        out = StringIO()
        call_command("usage_counts", stdout=out)
        text = out.getvalue()
        self.assertIn("Totals only", text)
        self.assertRegex(text, r"Supplement\s+1\s+1")
        for private in ("Pat Customer", "Rivera", "Oak St", "Secret Ln", "Goodwill", "500.00", "50000", Job.objects.first().job_number):
            self.assertNotIn(private, text)

    def test_an_empty_database_still_prints(self):
        CreditMemo.objects.all().delete()                       # credit memos protect their invoice
        Job.objects.all().delete()
        self.assertIn("All invoices", usage_counts.as_text(usage_counts.build()))
