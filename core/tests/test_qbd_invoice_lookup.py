"""Tests: a payment on an invoice that came from QuickBooks, sent after looking the invoice up there by its number (r373)."""
# ruff: noqa
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from .. import qbd, qbd_payments, qbd_start
from ..models import Invoice, InvoiceLine, Payment, QbdJob, QbdPaymentPush
from ..qbo_import import IMPORTED_PAYMENT_REF
from .test_qbd import rs
from .test_r307 import PayBase


def found(num="1234", txn="QB-INV-7", cust="L4-1", name="Smith, Pat:Re-roof 2026.10.02", balance="1000.00", paid="false", linked="", ar="AR-QB"):
    return (f"<InvoiceRet><TxnID>{txn}</TxnID><CustomerRef><ListID>{cust}</ListID><FullName>{name}</FullName></CustomerRef>"
            f"<ARAccountRef><ListID>{ar}</ListID></ARAccountRef><RefNumber>{num}</RefNumber><IsPaid>{paid}</IsPaid><BalanceRemaining>{balance}</BalanceRemaining>{linked}</InvoiceRet>")


def linked(amount="-500.00", day="2026-11-20"):
    return f"<LinkedTxn><TxnID>P-1</TxnID><TxnType>ReceivePayment</TxnType><TxnDate>{day}</TxnDate><Amount>{amount}</Amount></LinkedTxn>"


class LookupBase(PayBase):
    def setUp(self):
        super().setUp()
        self.qinv = Invoice.objects.create(job=self.job1, kind="final", status="sent", sent_at=timezone.now(), source_ref="1234")
        InvoiceLine.objects.create(invoice=self.qinv, description="Roof", quantity=1, unit_price_cents=100000)

    def qpay(self, cents=50000, **kw):
        kw.setdefault("method", "card"); kw.setdefault("received_at", timezone.localdate())
        return Payment.objects.create(invoice=self.qinv, amount_cents=cents, **kw)

    def go(self):
        t = self.login()[0]
        return t, self.send(t, "")

    def answer(self, rows, code="0", msg="Status OK"):
        """Run the look-up through the Web Connector and answer it. -> the request QuickBooks was asked."""
        t, req = self.go()
        self.reply(t, rs("InvoiceQuery", rows, code=code, msg=msg))
        return req


class Rules(LookupBase):
    def test_a_payment_on_an_invoice_from_quickbooks_is_ready(self):
        self.assertEqual(qbd_payments.blocked(self.qpay()), "")

    def test_housecall_pro_invoices_and_long_numbers_are_still_held(self):
        hcp = Invoice.objects.create(job=self.job1, kind="final", status="sent", sent_at=timezone.now(), source_ref="HCP-77")
        p = Payment.objects.create(invoice=hcp, method="check", amount_cents=100, received_at=timezone.localdate())
        self.assertEqual(qbd_payments.blocked(p), "The invoice is not in QuickBooks yet.")
        self.qinv.source_ref = "123456789012"; self.qinv.save()
        self.assertIn("too long", qbd_payments.blocked(self.qpay()))

    def test_payments_the_import_made_are_already_in_quickbooks(self):
        p = self.qpay(method="check", reference=IMPORTED_PAYMENT_REF)
        self.assertEqual(qbd_payments.blocked(p), "This payment came from QuickBooks.")
        self.assertNotIn(p, list(qbd_start.kind("payment").due(timezone.localdate())))         # and not counted as waiting on the dashboard

    def test_the_invoice_number_shows_the_quickbooks_number(self):
        self.assertTrue(qbd.invoices_number(self.qinv).endswith("(QuickBooks #1234)"))
        self.assertNotIn("QuickBooks", qbd.invoices_number(self.inv1))


class Sending(LookupBase):
    def test_round_trip_reads_first_then_sends_the_payment_on_the_found_invoice(self):
        p = self.qpay(reference="ch_1")
        push = qbd_payments.send(p, self.owner)
        self.assertEqual(push.job.kind, "invoice_find")
        self.assertIn("Looking up invoice 1234", qbd_payments.note(push))
        req = self.answer(found(linked=linked("-200.00")))
        self.assertIn('<InvoiceQueryRq requestID="', req)
        self.assertIn("<RefNumber>1234</RefNumber><IncludeLinkedTxns>true</IncludeLinkedTxns></InvoiceQueryRq>", req)
        push.refresh_from_db()
        self.assertEqual((push.outcome, push.job.kind), ("waiting", "payment_add"))
        body = push.job.body
        self.assertIn("<CustomerRef><ListID>L4-1</ListID></CustomerRef><ARAccountRef><ListID>AR-QB</ListID></ARAccountRef>", body)   # the invoice's own receivable account
        self.assertIn("<AppliedToTxnAdd><TxnID>QB-INV-7</TxnID><PaymentAmount>500.00</PaymentAmount></AppliedToTxnAdd>", body)
        self.assertIn("payment on QuickBooks invoice 1234", body)
        t, req = self.go()
        self.assertIn("ReceivePaymentAddRq", req)
        self.reply(t, rs("ReceivePaymentAdd", "<ReceivePaymentRet><TxnID>PAY-1</TxnID></ReceivePaymentRet>"))
        push.refresh_from_db()
        self.assertEqual((push.outcome, push.txn_id), ("posted", "PAY-1"))

    def test_a_job_under_the_matched_customer_is_accepted(self):
        p = self.qpay()
        qbd_payments.send(p, self.owner)
        self.answer(found(cust="L9-9", name="Smith, Pat"))                      # filed on the customer itself, the match is its job
        push = QbdPaymentPush.objects.get(payment=p)
        self.assertEqual(push.job.kind, "payment_add")
        self.assertIn("<CustomerRef><ListID>L9-9</ListID></CustomerRef>", push.job.body)   # QuickBooks needs the invoice's own customer

    def refused(self, rows, code="0", msg="Status OK", cents=50000):
        p = self.qpay(cents)
        qbd_payments.send(p, self.owner)
        self.answer(rows, code, msg)
        push = QbdPaymentPush.objects.get(payment=p)
        self.assertEqual(push.outcome, "refused")
        self.assertFalse(QbdJob.objects.filter(kind="payment_add").exists())          # nothing was sent
        push.delete()
        return push.error

    def test_each_reason_the_look_up_stops(self):
        self.assertIn("QuickBooks has no invoice numbered 1234", self.refused("", code="1", msg="A query request did not find a matching object"))
        self.assertIn("2 invoices numbered 1234", self.refused(found() + found(txn="QB-INV-8")))
        self.assertIn('is for "Jones, Kim"', self.refused(found(cust="L8-8", name="Jones, Kim")))
        self.assertIn("as paid already", self.refused(found(paid="true", balance="0.00")))
        self.assertIn("only $300.00 left to pay", self.refused(found(balance="300.00")))
        why = self.refused(found(linked=linked("-500.00")))
        self.assertIn("already has a payment of $500.00 on invoice 1234 (2026-11-20)", why)
        self.assertIn("mark it as entered by hand", why)
        self.assertEqual(self.refused(found(num="12345")), "Not sent: QuickBooks has no invoice numbered 1234.")   # only an exact number counts

    def test_a_refused_look_up_can_be_sent_again(self):
        p = self.qpay()
        qbd_payments.send(p, self.owner)
        self.answer("", code="1", msg="none")
        self.assertEqual(qbd_payments.blocked(p), "")
        push = qbd_payments.send(p, self.owner)
        self.assertEqual(push.job.kind, "invoice_find")

    def test_a_look_up_that_never_answers_is_safe_to_try_again(self):
        p = self.qpay()
        qbd_payments.send(p, self.owner)
        t, _ = self.go()
        self.reply(t, "", hresult="0x80040400", message="boom")
        push = QbdPaymentPush.objects.get(payment=p)
        self.assertEqual(push.outcome, "refused")                                  # only a read: nothing can have been made
        self.assertIn("Nothing was sent", push.error)

    def test_the_payment_is_checked_again_after_the_look_up(self):
        p = self.qpay()
        qbd_payments.send(p, self.owner)
        Payment.objects.filter(pk=p.pk).update(fee_cents=300)                      # changed while the look-up waited
        self.answer(found())
        push = QbdPaymentPush.objects.get(payment=p)
        self.assertEqual(push.outcome, "refused")
        self.assertIn("surcharge", push.error)

    def test_switching_changes_off_meanwhile_stops_the_payment(self):
        p = self.qpay()
        push = qbd_payments.send(p, self.owner)
        t, _ = self.go()
        qbd.link().__class__.objects.filter(pk=1).update(writes_allowed=False)
        self.reply(t, rs("InvoiceQuery", found()))
        push.refresh_from_db()
        self.assertEqual(push.outcome, "refused")
        self.assertFalse(QbdJob.objects.filter(kind="payment_add").exists())

    def test_writes_off_means_not_even_the_look_up_is_queued(self):
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        with self.assertRaises(ValidationError):
            qbd_payments.send(self.qpay(), self.owner)
        self.assertFalse(QbdJob.objects.filter(kind="invoice_find").exists())


class Page(LookupBase):
    def test_the_page_lists_it_and_says_it_is_looked_up_first(self):
        p = self.qpay()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_payments"))
        self.assertContains(r, "(QuickBooks #1234)")
        self.assertContains(r, "looked up in QuickBooks by its number first")
        self.client.post(reverse("qbd_payments"), {"payment": [p.pk]})
        self.assertTrue(QbdJob.objects.filter(kind="invoice_find").exists())
        r = self.client.get(reverse("qbd_payments"))
        self.assertContains(r, "Looking up invoice 1234 in QuickBooks first.")
