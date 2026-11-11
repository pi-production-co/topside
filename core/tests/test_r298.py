"""Tests: sending deposit and final invoices to QuickBooks Desktop (r298)."""
# ruff: noqa
import re
from decimal import Decimal
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from .. import qbd, qbd_invoices
from ..models import ChangeLog, Invoice, InvoiceLine, QbdJob, QbdMatch, QbdPush, QbdRecord
from .test_qbd import HCP, QbdBase, rs


def rec(i, kind, name, detail=""):
    return QbdRecord.objects.create(kind=kind, list_id=f"L{i}-1", full_name=name, name=name.split(":")[-1], detail=detail)


class Base(QbdBase):
    def setUp(self):
        super().setUp()
        self.item = rec(1, "item", "Roofing Services", "Service")
        self.depitem = rec(2, "item", "Deposit", "NonInventory")
        self.ar = rec(3, "account", "Accounts Receivable", "AccountsReceivable")
        self.cust = rec(4, "customer", "Smith, Pat:Re-roof 2026.10.02")
        QbdMatch.objects.create(job=self.job1, record=self.cust, how="exact", confirmed=True)
        lk = qbd.link()
        lk.invoice_item, lk.ar_account = self.item, self.ar
        lk.save()
        self.on_writes()

    def on_writes(self):
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=False, writes_allowed=True, company_file="", refresh_hours=0)

    def make(self, **kw):
        return self.inv(**kw)


class Rules(Base):
    def test_a_good_invoice_is_ready_and_the_request_is_exact(self):
        i = self.make()
        self.assertEqual(qbd_invoices.blocked(i), "")
        body = qbd_invoices.body_for(i, 7, qbd.link())
        self.assertIn('<InvoiceAddRq requestID="7"><InvoiceAdd><CustomerRef><ListID>L4-1</ListID></CustomerRef><ARAccountRef><ListID>L3-1</ListID></ARAccountRef>', body)
        self.assertIn(f"<RefNumber>INV-{i.pk:04d}</RefNumber>", body)
        self.assertIn("<ItemRef><ListID>L1-1</ListID></ItemRef><Desc>Roof</Desc><Quantity>1</Quantity><Rate>1000.00</Rate><Amount>1000.00</Amount>", body)
        self.assertNotIn("Tax", body)
        order = [body.index(t) for t in ("<CustomerRef>", "<ARAccountRef>", "<TxnDate>", "<RefNumber>", "<Memo>", "<InvoiceLineAdd>")]
        self.assertEqual(order, sorted(order))                      # QuickBooks insists on this element order

    def test_each_reason_for_holding_back(self):
        lk = qbd.link()
        self.assertIn("Not sent", qbd_invoices.blocked(self.make(status="draft")))
        self.assertIn("Voided", qbd_invoices.blocked(self.make(status="void")))
        self.assertIn("sales tax", qbd_invoices.blocked(self.make(rate=Decimal("0.095"))))
        prog = self.make(); prog.kind = "progress"; prog.save()
        self.assertIn("not sent yet", qbd_invoices.blocked(prog))
        imp = self.make(); imp.source_ref = "1234"; imp.save()
        self.assertIn("came from QuickBooks", qbd_invoices.blocked(imp))
        old = self.make(sent=timezone.now() - timedelta(days=60))
        self.assertIn("before the start", qbd_invoices.blocked(old, since=timezone.localdate() - timedelta(days=14)))
        QbdMatch.objects.all().delete()
        self.assertIn("not matched", qbd_invoices.blocked(self.make()))
        QbdMatch.objects.create(job=self.job1, record=self.cust, confirmed=False)           # a suggestion nobody confirmed is not a match
        self.assertIn("not matched", qbd_invoices.blocked(self.make()))
        QbdMatch.objects.all().delete()
        QbdMatch.objects.create(job=self.job1, record=self.cust, confirmed=True)
        lk.invoice_item = None; lk.save()
        self.assertIn("No invoice item", qbd_invoices.blocked(self.make()))

    def test_deposits_use_the_deposit_item_when_one_is_chosen(self):
        lk = qbd.link(); lk.deposit_item = self.depitem; lk.save()
        i = self.make(); i.kind = "deposit"; i.save()
        self.assertIn("<ListID>L2-1</ListID></ItemRef>", qbd_invoices.body_for(i, 1, qbd.link()))
        f = self.make()
        self.assertIn("<ListID>L1-1</ListID></ItemRef>", qbd_invoices.body_for(f, 1, qbd.link()))


class Sending(Base):
    def go(self):
        """Sign in and take the first queued request (the host description rides along with it). Returns (ticket, request)."""
        t = self.login()[0]
        return t, self.send(t, HCP)

    def test_writes_off_means_nothing_is_queued(self):
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        with self.assertRaises(ValidationError):
            qbd_invoices.send(self.make(), self.owner)
        self.assertFalse(QbdJob.objects.exists())
        self.assertFalse(QbdPush.objects.exists())

    def test_full_round_trip_and_never_twice(self):
        i = self.make()
        push = qbd_invoices.send(i, self.owner)
        self.assertEqual(push.outcome, "waiting")
        with self.assertRaises(ValidationError):
            qbd_invoices.send(i, self.owner)                            # on its way: refused
        t, req = self.go()
        self.assertIn("InvoiceAddRq", req)
        self.reply(t, rs("InvoiceAdd", "<InvoiceRet><TxnID>ABC-123</TxnID><EditSequence>9</EditSequence><RefNumber>%s</RefNumber></InvoiceRet>" % push.ref_number))
        push.refresh_from_db()
        self.assertEqual((push.outcome, push.txn_id), ("posted", "ABC-123"))
        with self.assertRaises(ValidationError):
            qbd_invoices.send(i, self.owner)                            # in QuickBooks: refused
        self.assertEqual(QbdJob.objects.filter(kind="invoice_add").count(), 1)

    def test_quickbooks_saying_no_can_be_tried_again_but_a_silent_failure_cannot(self):
        i = self.make()
        qbd_invoices.send(i, self.owner)
        t, _ = self.go()
        self.reply(t, rs("InvoiceAdd", "", code="3140", msg="Reference to Customer is invalid"))
        p = QbdPush.objects.get(invoice=i)
        self.assertEqual(p.outcome, "refused")
        self.assertIn("3140", p.error)
        qbd_invoices.send(i, self.owner)                                # known not made: allowed again
        t, _ = self.go()
        self.reply(t, "", hresult="0x80040400", message="boom")         # no real answer: unknown
        p.refresh_from_db()
        self.assertEqual(p.outcome, "unknown")
        with self.assertRaises(ValidationError):
            qbd_invoices.send(i, self.owner)
        qbd_invoices.reset(p, self.owner)                               # a person looked: not there
        self.assertEqual(qbd_invoices.blocked(i), "")

    def test_an_answer_that_never_came_is_unknown_and_a_cleared_waiting_one_is_not(self):
        a, b = self.make(), self.make()
        qbd_invoices.send(a, self.owner)
        qbd_invoices.send(b, self.owner)
        j = QbdJob.objects.get(pk=QbdPush.objects.get(invoice=a).job_id)
        j.status, j.sent_at = "sent", timezone.now() - timedelta(hours=2)
        j.save()
        qbd._requeue_stale()
        self.assertEqual(QbdPush.objects.get(invoice=a).outcome, "unknown")
        qbd.clear_waiting(self.owner)
        self.assertEqual(QbdPush.objects.get(invoice=b).outcome, "refused")

    def test_switching_changes_off_stops_a_queued_invoice_before_it_is_sent(self):
        i = self.make()
        qbd_invoices.send(i, self.owner)
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=False, writes_allowed=False, company_file="", refresh_hours=0)
        t, req = self.go()
        self.assertEqual(req, "")
        self.assertEqual(QbdPush.objects.get(invoice=i).outcome, "refused")


class Page(Base):
    def test_owner_sends_ticked_invoices_and_others_cannot(self):
        a, b = self.make(), self.make()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_invoices"))
        self.assertContains(r, f"INV-{a.pk:04d}")
        self.assertContains(r, "Smith, Pat:Re-roof 2026.10.02")
        self.client.post(reverse("qbd_invoices"), {"invoice": [a.pk], "since": str(timezone.localdate() - timedelta(days=30))})
        self.assertEqual(list(QbdPush.objects.values_list("invoice_id", flat=True)), [a.pk])
        self.client.force_login(self.bookie)
        self.assertEqual(self.client.post(reverse("qbd_invoices"), {"invoice": [b.pk]}).status_code, 403)
        self.assertEqual(QbdPush.objects.count(), 1)

    def test_reset_needs_the_tick_box(self):
        i = self.make()
        p = qbd_invoices.send(i, self.owner)
        QbdPush.objects.filter(pk=p.pk).update(outcome="unknown")
        self.client.force_login(self.owner)
        self.client.post(reverse("qbd_invoices"), {"action": "reset", "push": p.pk})
        self.assertTrue(QbdPush.objects.filter(pk=p.pk).exists())
        self.client.post(reverse("qbd_invoices"), {"action": "reset", "push": p.pk, "looked": "1"})
        self.assertFalse(QbdPush.objects.filter(pk=p.pk).exists())


class RecentList(Base):
    def test_page_says_why_a_new_invoice_is_not_ready(self):
        from ..models import Invoice
        d = self.make(); d.status = Invoice.Status.DRAFT; d.save()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_invoices"))
        self.assertContains(r, "what is holding each one")
        self.assertContains(r, "Not sent to the customer yet.")
