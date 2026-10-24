"""Tests: manual journal entries and the ledger check (accounting C4 and C5)."""
# ruff: noqa
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from .. import bills, ledger, ledger_check, posting
from ..models import Account, Bill, BrandSettings, ChangeLog, Invoice, InvoiceLine, JournalEntry, JournalLine, Payment
from .test_posting_customers import CustomerBase


class ManualTests(CustomerBase):
    def lines(self, cents=5000):
        return [{"account": self.auto, "debit": cents}, {"account": self.cash_acct, "credit": cents}]

    def setUp(self):
        super().setUp()
        self.cash_acct = self.bank

    def test_posts_logs_and_reverses(self):
        e = posting.post_manual(self.bookie, self.today, "Correct fuel", self.lines())
        self.assertEqual(e.source, "manual")
        self.assertTrue(ChangeLog.objects.filter(model="journalentry", object_id=e.pk).exists())
        m = posting.reverse_manual(e, self.bookie, "typo")
        self.assertEqual(m.reversal_of, e)
        self.assertEqual(self.bal(self.auto), 0)
        with self.assertRaises(ValidationError):
            posting.reverse_manual(e, self.bookie, "again")

    def test_rules(self):
        with self.assertRaises(ValidationError):
            posting.post_manual(self.bookie, self.today, "", self.lines())
        with self.assertRaises(ValidationError):
            posting.post_manual(self.bookie, self.today - timedelta(days=90), "old", self.lines())
        with self.assertRaises(ValidationError):                       # accounts payable / receivable are off limits
            posting.post_manual(self.bookie, self.today, "x", [{"account": self.ap, "debit": 5}, {"account": self.bank, "credit": 5}])
        with self.assertRaises(ValidationError):
            posting.post_manual(self.bookie, self.today, "x", [{"account": self.ar, "debit": 5}, {"account": self.bank, "credit": 5}])
        with self.assertRaises(PermissionDenied):
            posting.post_manual(self.office, self.today, "x", self.lines())

    def test_cannot_post_before_ledger_on_and_cannot_reverse_auto_entries(self):
        i = self.inv(1000)
        auto = JournalEntry.objects.filter(source="invoice").first()
        with self.assertRaises(ValidationError):
            posting.reverse_manual(auto, self.owner, "no")
        b = BrandSettings.objects.get(pk=1)
        b.ledger_start = None
        b.save()
        with self.assertRaises(ValidationError):
            posting.post_manual(self.bookie, self.today, "x", self.lines())

    def test_pages(self):
        self.client.force_login(self.bookie)
        self.assertEqual(self.client.get(reverse("journal_list")).status_code, 200)
        r = self.client.post(reverse("journal_new"), {
            "date": self.today.isoformat(), "memo": "Adjust", "account_0": self.auto.pk, "debit_0": "12.50", "account_1": self.bank.pk, "credit_1": "12.50",
            "job_0": self.job1.job_number}, follow=True)
        self.assertContains(r, "Posted JE-")
        e = JournalEntry.objects.get(memo="Adjust")
        self.assertEqual(JournalLine.objects.get(entry=e, account=self.auto).job, self.job1)
        self.assertContains(self.client.get(reverse("journal_list") + "?q=adjust"), e.number)
        r = self.client.post(reverse("journal_detail", args=[e.pk]), {"reason": "oops"}, follow=True)
        self.assertContains(r, "Reversed.")
        self.assertContains(self.client.get(reverse("journal_detail", args=[e.pk])), "Reversed by")

    def test_page_errors_keep_the_form(self):
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("journal_new"), {"date": self.today.isoformat(), "memo": "Bad", "account_0": self.auto.pk, "debit_0": "5", "account_1": self.bank.pk, "credit_1": "4"})
        self.assertContains(r, "out of balance")
        self.assertContains(r, 'value="Bad"')
        r = self.client.post(reverse("journal_new"), {"date": self.today.isoformat(), "memo": "Bad", "account_0": self.auto.pk, "debit_0": "5", "account_1": self.bank.pk, "credit_1": "5", "job_0": "NOPE"})
        self.assertContains(r, "no job numbered")

    def test_office_can_look_not_post_or_reverse(self):
        e = posting.post_manual(self.bookie, self.today, "x", self.lines())
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("journal_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("journal_new")).status_code, 403)
        self.assertEqual(self.client.post(reverse("journal_detail", args=[e.pk]), {"reason": "x"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("ledger_check")).status_code, 403)


class CheckTests(CustomerBase):
    def test_matches_after_normal_activity(self):
        i = self.inv(100000)
        self.pay(i, 20000)
        b = self.make()
        bills.pay_bill(self.bookie, b, amount_cents=3000, method="check", paid_on=self.today)
        v = self.make()
        bills.void_bill(v, self.owner, "dup")
        res = ledger_check.run()
        self.assertEqual(res["differences"], [])
        self.assertEqual(res["totals"]["ar_ledger"], res["totals"]["ar_should"])
        self.assertEqual(res["totals"]["ap_ledger"], -7000)
        self.assertEqual(res["totals"]["ap_should"], -7000)

    def test_detects_and_fixes_a_bill_entered_behind_the_ledgers_back(self):
        from ..models import BillLine
        b = self.make()
        # a bill created without going through bills.create_bill (as a raw import might)
        raw = Bill.objects.create(supplier=self.supplier, bill_date=self.today, due_date=self.today)
        BillLine.objects.create(bill=raw, account=self.mat, amount_cents=7700)
        res = ledger_check.run()
        self.assertEqual([d["pk"] for d in res["differences"]], [raw.pk])
        self.assertEqual((res["differences"][0]["ledger"], res["differences"][0]["should"]), (0, -7700))
        self.client.force_login(self.bookie)
        self.assertContains(self.client.get(reverse("ledger_check")), "1 difference")
        r = self.client.post(reverse("ledger_check"), follow=True)
        self.assertContains(r, "Brought 1 record")
        self.assertEqual(ledger_check.run()["differences"], [])
        self.assertContains(self.client.get(reverse("ledger_check")), "Everything matches.")

    def test_detects_a_customer_record_that_missed_its_entry(self):
        i = self.inv(5000)
        Invoice.objects.filter(pk=i.pk).update(status="void")           # queryset update sends no signal
        res = ledger_check.run()
        self.assertEqual(len(res["differences"]), 1)
        ledger_check.fix(self.owner)
        self.assertEqual(ledger_check.run()["differences"], [])
        self.assertEqual(self.bal(self.ar), 0)

    def test_off_ledger_page(self):
        b = BrandSettings.objects.get(pk=1)
        b.ledger_start = None
        b.save()
        self.client.force_login(self.bookie)
        self.assertContains(self.client.get(reverse("ledger_check")), "not switched on")
