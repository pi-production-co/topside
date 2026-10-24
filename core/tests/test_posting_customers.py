"""Tests: invoices, customer payments, credits and refunds posting to the ledger (accounting C3)."""
# ruff: noqa
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from .. import credits, ledger, posting
from ..models import Account, AccountMap, Invoice, InvoiceLine, JournalEntry, JournalLine, Payment, CreditMemo
from .test_posting import PostingBase


class CustomerBase(PostingBase):
    def setUp(self):
        super().setUp()
        self.tax = Account.objects.create(name="Sales Tax Payable", kind="liability")
        self.on(self.today - timedelta(days=30))

    def inv(self, total=100000, status="sent", rate=0, sent=None):
        i = Invoice.objects.create(job=self.job1, kind="final", status=status, sent_at=sent or timezone.now(), tax_rate=rate)
        InvoiceLine.objects.create(invoice=i, description="Roof", quantity=1, unit_price_cents=total)
        return i

    def pay(self, i, cents, day=None, **kw):
        return Payment.objects.create(invoice=i, method="check", amount_cents=cents, received_at=day or self.today, **kw)

    def tb_ok(self):
        self.assertTrue(ledger.trial_balance()["balanced"])


class InvoiceTests(CustomerBase):
    def test_draft_posts_nothing_sending_posts_ar_and_income_tagged_to_job(self):
        i = self.inv(status="draft")
        self.assertEqual(JournalEntry.objects.filter(source="invoice").count(), 0)
        i.status = "sent"
        i.save()
        self.assertEqual((self.bal(self.ar), self.bal(self.inc)), (100000, 100000))
        self.assertEqual(JournalLine.objects.filter(account=self.ar).first().job, self.job1)
        i.save()                                                     # saving again changes nothing
        self.assertEqual(JournalEntry.objects.filter(source="invoice").count(), 1)
        self.tb_ok()

    def test_sales_tax_split_only_when_account_chosen(self):
        i = self.inv(100000, rate=Decimal("0.1000"))
        self.assertEqual((self.bal(self.ar), self.bal(self.inc)), (110000, 110000))      # no tax account: everything is income
        AccountMap.objects.create(role="tax", account=self.tax)
        j = self.inv(100000, rate=Decimal("0.1000"))
        self.assertEqual(self.bal(self.tax), 10000)
        self.assertEqual(self.bal(self.inc), 110000 + 100000)
        self.tb_ok()

    def test_editing_a_sent_invoice_posts_only_the_difference(self):
        i = self.inv(100000)
        InvoiceLine.objects.create(invoice=i, description="Extra", quantity=1, unit_price_cents=5000)
        self.assertEqual((self.bal(self.ar), self.bal(self.inc)), (105000, 105000))
        i.lines.filter(description="Extra").first().delete()
        self.assertEqual(self.bal(self.ar), 100000)
        self.assertEqual(JournalEntry.objects.filter(source="invoice").count(), 3)         # original, +50, -50: a trail, never an edit
        self.tb_ok()

    def test_void_takes_it_back_and_resend_puts_it_back(self):
        i = self.inv(100000)
        i.status = "void"
        i.save()
        self.assertEqual((self.bal(self.ar), self.bal(self.inc)), (0, 0))
        i.status = "sent"
        i.save()
        self.assertEqual(self.bal(self.ar), 100000)
        self.tb_ok()

    def test_invoice_sent_before_start_stays_out(self):
        i = self.inv(sent=timezone.now() - timedelta(days=90))
        self.assertEqual(self.bal(self.ar), 0)
        i.status = "void"
        i.save()
        self.assertEqual(JournalEntry.objects.filter(source="invoice").count(), 0)

    def test_deleting_an_invoice_takes_it_out(self):
        i = self.inv(100000)
        self.pay(i, 40000)
        i.delete()
        self.assertEqual((self.bal(self.ar), self.bal(self.inc), self.bal(self.bank)), (0, 0, 0))
        self.tb_ok()


class PaymentTests(CustomerBase):
    def test_payment_moves_ar_to_bank_and_delete_restores(self):
        i = self.inv(100000)
        p = self.pay(i, 30000)
        self.assertEqual((self.bal(self.ar), self.bal(self.bank)), (70000, 30000))
        p.delete()
        self.assertEqual((self.bal(self.ar), self.bal(self.bank)), (100000, 0))
        self.tb_ok()

    def test_edited_payment_amount_posts_the_difference(self):
        i = self.inv(100000)
        p = self.pay(i, 30000)
        p.amount_cents = 45000
        p.save()
        self.assertEqual((self.bal(self.ar), self.bal(self.bank)), (55000, 45000))
        self.tb_ok()

    def test_card_fee_is_income_and_lands_in_bank(self):
        i = self.inv(100000)
        Payment.objects.create(invoice=i, method="card", amount_cents=100000, received_at=self.today, fee_cents=3000)
        self.assertEqual(self.bal(self.bank), 103000)
        self.assertEqual(self.bal(self.ar), 0)
        self.assertEqual(self.bal(self.inc), 100000 + 3000)
        self.tb_ok()

    def test_payment_before_start_is_left_out(self):
        i = self.inv(100000)
        self.pay(i, 5000, day=self.today - timedelta(days=60))
        self.assertEqual(self.bal(self.bank), 0)


class CreditRefundTests(CustomerBase):
    def test_credit_issue_and_void(self):
        i = self.inv(100000)
        m = credits.issue(self.bookie, i, amount_cents=25000, issued_on=self.today, reason="Goodwill")
        self.assertEqual((self.bal(self.ar), self.bal(self.inc)), (75000, 75000))
        credits.void(m, self.owner, "mistake")
        self.assertEqual((self.bal(self.ar), self.bal(self.inc)), (100000, 100000))
        self.tb_ok()

    def test_credit_then_refund_leaves_ar_zero_and_bank_down(self):
        i = self.inv(100000)
        self.pay(i, 100000)
        credits.issue(self.bookie, i, amount_cents=20000, issued_on=self.today, reason="Price cut")
        self.assertEqual(self.bal(self.ar), -20000)
        credits.refund(self.bookie, i, amount_cents=20000, method="check", paid_on=self.today)
        self.assertEqual((self.bal(self.ar), self.bal(self.bank), self.bal(self.inc)), (0, 80000, 80000))
        self.tb_ok()


class LockAndBackfillTests(CustomerBase):
    def test_locked_month_change_posts_today_with_a_note(self):
        from .. import books
        i = self.inv(100000)
        end = books.past_month_ends(1)[0]
        books.set_lock(end, self.owner)
        p = self.pay(i, 1000, day=end)                           # a payment dated in a locked month (as an import might)
        e = JournalEntry.objects.get(source_key=f"payment:{p.pk}:1")
        self.assertEqual(e.date, self.today)
        self.assertIn("locked", e.memo)

    def test_enable_backfills_existing_customer_records(self):
        from ..models import BrandSettings
        JournalEntry.objects.all().delete()
        b = BrandSettings.objects.get(pk=1)
        b.ledger_start = None
        b.save()
        i = self.inv(100000)
        self.pay(i, 10000)
        credits.issue(self.bookie, i, amount_cents=5000, issued_on=self.today, reason="x")
        self.assertEqual(JournalEntry.objects.count(), 0)
        n = posting.enable(self.today - timedelta(days=5), self.owner)
        self.assertEqual((n["invoices"], n["customer_payments"], n["credits"]), (1, 1, 1))
        self.assertEqual((self.bal(self.ar), self.bal(self.bank)), (85000, 10000))
        self.tb_ok()
