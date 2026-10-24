"""Tests: credit memos, refunds, aging upgrade, customer statements and the month lock on customer payments (accounting B1 and B2)."""
# ruff: noqa
from datetime import date, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from .. import books, credits, receivables, statements
from ..models import ChangeLog, CreditMemo, Invoice, InvoiceLine, Payment
from .common import PhotoBase


class CreditBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.owner = self.staffer("owner")
        self.bookie = self.staffer("bookkeeper")
        self.today = timezone.localdate()

    def inv(self, total=100000, paid=0, due_days=-10, job=None, status="sent"):
        i = Invoice.objects.create(job=job or self.job1, kind="final", status=status, sent_at=timezone.now(), due_date=self.today + timedelta(days=due_days))
        InvoiceLine.objects.create(invoice=i, description="Roof", quantity=1, unit_price_cents=total)
        if paid:
            Payment.objects.create(invoice=i, method="check", amount_cents=paid, received_at=self.today)
        return i

    def credit(self, i, cents, user=None, **kw):
        kw.setdefault("issued_on", self.today)
        kw.setdefault("reason", "Goodwill")
        return credits.issue(user or self.bookie, i, amount_cents=cents, **kw)


class IssueTests(CreditBase):
    def test_credit_lowers_the_balance_and_is_numbered(self):
        i = self.inv(100000)
        m = self.credit(i, 25000)
        self.assertEqual(i.balance_cents, 75000)
        self.assertEqual(i.credit_cents, 25000)
        self.assertEqual(m.number, f"CM-{m.pk:05d}")

    def test_cannot_credit_more_than_the_invoice_total(self):
        i = self.inv(100000)
        self.credit(i, 60000)
        with self.assertRaises(ValidationError):
            self.credit(i, 40001)
        self.credit(i, 40000)
        self.assertEqual(i.balance_cents, 0)

    def test_credit_on_a_paid_invoice_makes_it_owe_the_customer(self):
        i = self.inv(100000, paid=100000)
        self.credit(i, 15000)
        self.assertEqual(i.balance_cents, -15000)
        self.assertEqual(credits.refundable_cents(i), 15000)

    def test_needs_reason_positive_amount_and_a_sent_invoice(self):
        i = self.inv()
        with self.assertRaises(ValidationError):
            self.credit(i, 100, reason=" ")
        with self.assertRaises(ValidationError):
            self.credit(i, 0)
        for status in ("draft", "void"):
            with self.assertRaises(ValidationError):
                self.credit(self.inv(status=status), 100)

    def test_permissions(self):
        i = self.inv()
        with self.assertRaises(PermissionDenied):
            self.credit(i, 100, user=self.office)
        with self.assertRaises(PermissionDenied):
            self.credit(i, 100, user=self.dispatch)
        self.credit(i, 100, user=self.owner)

    def test_locked_month_blocks_issue_and_void(self):
        i = self.inv()
        end = books.past_month_ends(1)[0]
        old = self.credit(i, 100, issued_on=end - timedelta(days=40))
        books.set_lock(end, self.owner)
        with self.assertRaises(ValidationError):
            self.credit(i, 100, issued_on=end)
        with self.assertRaises(ValidationError):
            credits.void(old, self.owner, "late")

    def test_issue_is_logged_on_the_job(self):
        i = self.inv()
        m = self.credit(i, 5000, reason="Late start")
        row = ChangeLog.objects.get(model="creditmemo", object_id=m.pk)
        self.assertEqual(row.job, i.job)
        self.assertIn("Late start", row.changes[0]["new"])


class VoidAndRefundTests(CreditBase):
    def test_void_restores_the_balance_and_keeps_the_row(self):
        i = self.inv(100000)
        m = self.credit(i, 25000)
        credits.void(m, self.bookie, "typo")
        m.refresh_from_db()
        self.assertEqual((m.status, m.void_reason, m.voided_by), ("void", "typo", self.bookie))
        self.assertEqual(Invoice.objects.get(pk=i.pk).balance_cents, 100000)
        with self.assertRaises(ValidationError):
            credits.void(m, self.bookie, "again")
        with self.assertRaises(ValidationError):
            credits.void(self.credit(i, 100), self.bookie, "")

    def test_void_needs_change_permission(self):
        m = self.credit(self.inv(), 100)
        with self.assertRaises(PermissionDenied):
            credits.void(m, self.office, "no")

    def test_refund_pays_back_an_overpayment_as_a_negative_payment(self):
        i = self.inv(100000, paid=100000)
        self.credit(i, 15000)
        p = credits.refund(self.bookie, i, amount_cents=15000, method="check", paid_on=self.today, reference="1042")
        self.assertEqual((p.amount_cents, p.reference), (-15000, "Refund 1042"))
        i = Invoice.objects.get(pk=i.pk)
        self.assertEqual(i.balance_cents, 0)
        self.assertEqual(credits.refundable_cents(i), 0)

    def test_cannot_refund_more_than_is_owed_back(self):
        i = self.inv(100000, paid=100000)
        self.credit(i, 15000)
        with self.assertRaises(ValidationError):
            credits.refund(self.bookie, i, amount_cents=15001, method="check", paid_on=self.today)
        with self.assertRaises(ValidationError):
            credits.refund(self.bookie, self.inv(100000), amount_cents=100, method="check", paid_on=self.today)     # nothing overpaid
        with self.assertRaises(ValidationError):
            credits.refund(self.bookie, i, amount_cents=100, method="insurance_check", paid_on=self.today)

    def test_refund_permission_and_lock(self):
        i = self.inv(100000, paid=100000)
        self.credit(i, 15000)
        with self.assertRaises(PermissionDenied):
            credits.refund(self.office, i, amount_cents=100, method="check", paid_on=self.today)
        end = books.past_month_ends(1)[0]
        books.set_lock(end, self.owner)
        with self.assertRaises(ValidationError):
            credits.refund(self.bookie, i, amount_cents=100, method="check", paid_on=end)


class ScreenTests(CreditBase):
    def test_invoice_page_shows_credit_buttons_and_the_credit_to_the_customer(self):
        i = self.inv(100000, paid=100000)
        self.client.force_login(self.bookie)
        r = self.client.get(reverse("invoice_print", args=[i.pk]))
        self.assertContains(r, "issue-credit-link")
        self.assertNotContains(r, "refund-link")
        self.credit(i, 15000, reason="Late start")
        r = self.client.get(reverse("invoice_print", args=[i.pk]))
        self.assertContains(r, "refund-link")
        self.assertContains(r, "invoice-credits")
        self.assertContains(r, "Late start")

    def test_office_sees_credits_but_not_the_buttons(self):
        i = self.inv()
        self.credit(i, 100)
        self.client.force_login(self.office)
        r = self.client.get(reverse("invoice_print", args=[i.pk]))
        self.assertNotContains(r, "issue-credit-link")
        self.assertContains(r, "invoice-credits")
        self.assertEqual(self.client.get(reverse("credit_new", args=[i.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("refund_new", args=[i.pk])).status_code, 403)

    def test_issue_credit_from_the_screen(self):
        i = self.inv(100000)
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("credit_new", args=[i.pk]), {"amount": "250.00", "date": self.today.isoformat(), "reason": "Price match"}, follow=True)
        self.assertContains(r, "issued")
        self.assertEqual(Invoice.objects.get(pk=i.pk).balance_cents, 75000)

    def test_screen_errors_are_plain(self):
        i = self.inv(100000)
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("credit_new", args=[i.pk]), {"amount": "5000", "date": self.today.isoformat(), "reason": "x"})
        self.assertContains(r, "can still be credited")

    def test_void_and_refund_from_the_screens(self):
        i = self.inv(100000, paid=100000)
        m = self.credit(i, 15000)
        self.client.force_login(self.bookie)
        r = self.client.post(reverse("refund_new", args=[i.pk]), {"method": "check", "amount": "150.00", "date": self.today.isoformat(), "reference": "7"}, follow=True)
        self.assertContains(r, "Refund of 150.00 recorded")
        self.assertEqual(Invoice.objects.get(pk=i.pk).balance_cents, 0)
        self.client.post(reverse("credit_void", args=[m.pk]), {"reason": "oops"}, follow=True)
        m.refresh_from_db()
        self.assertEqual(m.status, "void")

    def test_customer_link_shows_the_credit(self):
        from .. import invoice_share
        i = self.inv(100000)
        self.credit(i, 5000, reason="Courtesy")
        token = invoice_share.ensure_token(i)
        r = self.client.get(reverse("invoice_public", args=[token]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Courtesy")
        self.assertContains(r, "$950.00")                         # the balance already reflects the credit


class AgingTests(CreditBase):
    def test_credits_reduce_what_is_owed_and_negative_balances_are_listed(self):
        a = self.inv(100000, due_days=-40)
        self.credit(a, 30000)
        b = self.inv(50000, paid=50000, job=self.job2)
        self.credit(b, 5000)
        r = receivables.build()
        self.assertEqual(r["overdue"][0]["balance_cents"], 70000)
        self.assertEqual(r["refunds_due"][0]["owed_back_cents"], 5000)
        self.assertEqual(r["refunds_due_total"], "$50.00")

    def test_by_customer_and_not_yet_due(self):
        self.inv(100000, due_days=-5)
        self.inv(20000, due_days=30)
        self.inv(7000, due_days=-50, job=self.job2)
        r = receivables.build()
        by = {x["customer"]: x for x in r["by_customer"]}
        self.assertEqual(len(by), 2)
        self.assertEqual(r["by_customer"][0]["overdue_cents"], 100000)          # most overdue first
        self.assertEqual(r["not_due_total"], "$200.00")

    def test_page_renders_the_new_sections(self):
        a = self.inv(100000, due_days=-40)
        b = self.inv(50000, paid=50000, job=self.job2)
        self.credit(b, 5000)
        self.client.force_login(self.boss)
        r = self.client.get(reverse("unpaid_invoices"))
        self.assertContains(r, "owed-by-customer")
        self.assertContains(r, "refunds-due")
        self.assertContains(r, reverse("statement", args=[a.job.primary_contact_id]))


class StatementTests(CreditBase):
    def test_statement_totals_buckets_and_recent_activity(self):
        c = self.job1.primary_contact
        a = self.inv(100000, due_days=-45)                        # 31-60 late
        b = self.inv(30000, due_days=10)                          # current
        self.credit(a, 10000)
        Payment.objects.create(invoice=b, method="card", amount_cents=5000, received_at=self.today)
        doc = statements.build(c)
        self.assertEqual(doc["due_cents"], 90000 + 25000)
        self.assertEqual(doc["overdue_cents"], 90000)
        by = {x["label"]: x["cents"] for x in doc["aging"]}
        self.assertEqual((by["Current"], by["31-60 days late"]), (25000, 90000))
        self.assertEqual(len(doc["recent"]), 2)
        self.assertIn("$1,150.00", doc["message"])

    def test_other_customers_and_non_sent_invoices_are_left_out(self):
        self.inv(100000)
        self.inv(777, job=self.job2)
        self.inv(555, status="draft")
        self.inv(444, status="void")
        doc = statements.build(self.job1.primary_contact)
        self.assertEqual(doc["due_cents"], 100000)

    def test_credit_balance_shows(self):
        i = self.inv(100000, paid=100000)
        self.credit(i, 15000)
        doc = statements.build(self.job1.primary_contact)
        self.assertEqual(doc["credit_back"], "$150.00")
        self.assertEqual(doc["due_cents"], 0)

    def test_page_renders_for_invoice_viewers_only(self):
        c = self.job1.primary_contact
        self.inv(100000)
        self.client.force_login(self.office)
        r = self.client.get(reverse("statement", args=[c.pk]))
        self.assertContains(r, "Amount due")
        self.assertContains(r, "$1,000.00")
        self.client.force_login(self.dispatch)
        self.assertEqual(self.client.get(reverse("statement", args=[c.pk])).status_code, 403)


class CustomerPaymentLockTests(CreditBase):
    def test_recording_a_payment_in_a_locked_month_is_refused(self):
        i = self.inv(100000)
        end = books.past_month_ends(1)[0]
        books.set_lock(end, self.owner)
        self.client.force_login(self.boss)
        r = self.client.post(reverse("payment_new", args=[i.pk]), {"method": "check", "amount": "100.00", "date": end.isoformat(), "reference": ""})
        self.assertContains(r, "locked through")
        self.assertEqual(Payment.objects.count(), 0)
        r = self.client.post(reverse("payment_new", args=[i.pk]), {"method": "check", "amount": "100.00", "date": self.today.isoformat(), "reference": ""})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Payment.objects.count(), 1)
