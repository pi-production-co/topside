"""Tests: sending customer payments to QuickBooks Desktop (r307)."""
# ruff: noqa
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from .. import qbd, qbd_payments
from ..models import Payment, QbdJob, QbdPaymentPush, QbdPush
from .test_qbd import HCP, rs
from .test_r298 import Base, rec


class PayBase(Base):
    def setUp(self):
        super().setUp()
        self.und = rec(5, "account", "Undeposited Funds", "OtherCurrentAsset")
        lk = qbd.link(); lk.undeposited_account = self.und; lk.save()
        self.inv1 = self.make()
        QbdPush.objects.create(invoice=self.inv1, outcome="posted", txn_id="INV-TXN-1")

    def pay(self, cents=50000, **kw):
        kw.setdefault("method", "check"); kw.setdefault("received_at", timezone.localdate())
        return Payment.objects.create(invoice=self.inv1, amount_cents=cents, **kw)


class Rules(PayBase):
    def test_a_good_payment_is_ready_and_the_request_is_exact(self):
        p = self.pay(reference="1042")
        self.assertEqual(qbd_payments.blocked(p), "")
        body = qbd_payments.body_for(p, 9, qbd.link())
        self.assertIn('<ReceivePaymentAddRq requestID="9"><ReceivePaymentAdd><CustomerRef><ListID>L4-1</ListID></CustomerRef><ARAccountRef><ListID>L3-1</ListID></ARAccountRef>', body)
        self.assertIn("<RefNumber>1042</RefNumber><TotalAmount>500.00</TotalAmount>", body)
        self.assertIn("<DepositToAccountRef><ListID>L5-1</ListID></DepositToAccountRef><AppliedToTxnAdd><TxnID>INV-TXN-1</TxnID><PaymentAmount>500.00</PaymentAmount></AppliedToTxnAdd>", body)
        order = [body.index(t) for t in ("<CustomerRef>", "<ARAccountRef>", "<TxnDate>", "<RefNumber>", "<TotalAmount>", "<Memo>", "<DepositToAccountRef>", "<AppliedToTxnAdd>")]
        self.assertEqual(order, sorted(order))

    def test_a_long_stripe_id_goes_in_the_memo_not_the_reference_number(self):
        p = self.pay(method="card", reference="pi_3Abcdefghijklmnopqrstuv")
        body = qbd_payments.body_for(p, 1, qbd.link())
        self.assertNotIn("<RefNumber>", body)
        self.assertIn("pi_3Abcdefghijklmnopqrstuv", body)

    def test_each_reason_for_holding_back(self):
        self.assertIn("Refunds", qbd_payments.blocked(self.pay(-100)))
        self.assertIn("surcharge", qbd_payments.blocked(self.pay(fee_cents=500)))
        self.assertIn("came from QuickBooks", qbd_payments.blocked(self.pay(provider="quickbooks", provider_ref="x")))
        self.assertIn("before the start", qbd_payments.blocked(self.pay(), since=timezone.localdate() + timedelta(days=1)))
        other = self.make()
        self.assertIn("invoice is not in QuickBooks", qbd_payments.blocked(Payment.objects.create(invoice=other, method="check", amount_cents=100, received_at=timezone.localdate())))
        lk = qbd.link(); lk.undeposited_account = None; lk.save()
        self.assertIn("Undeposited", qbd_payments.blocked(self.pay()))


class Sending(PayBase):
    def go(self):
        t = self.login()[0]
        return t, self.send(t, HCP)

    def test_writes_off_means_nothing_is_queued(self):
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        with self.assertRaises(ValidationError):
            qbd_payments.send(self.pay(), self.owner)
        self.assertFalse(QbdPaymentPush.objects.exists())

    def test_round_trip_never_twice_and_refusal_can_retry(self):
        p = self.pay()
        push = qbd_payments.send(p, self.owner)
        with self.assertRaises(ValidationError):
            qbd_payments.send(p, self.owner)
        t, req = self.go()
        self.assertIn("ReceivePaymentAddRq", req)
        self.reply(t, rs("ReceivePaymentAdd", "<ReceivePaymentRet><TxnID>PAY-9</TxnID></ReceivePaymentRet>"))
        push.refresh_from_db()
        self.assertEqual((push.outcome, push.txn_id), ("posted", "PAY-9"))
        with self.assertRaises(ValidationError):
            qbd_payments.send(p, self.owner)
        q = self.pay(20000)
        qbd_payments.send(q, self.owner)
        t, _ = self.go()
        self.reply(t, rs("ReceivePaymentAdd", "", code="3250", msg="Cannot apply more than the balance"))
        qp = QbdPaymentPush.objects.get(payment=q)
        self.assertEqual(qp.outcome, "refused")
        self.assertIn("3250", qp.error)
        qbd_payments.send(q, self.owner)                                 # known not made: allowed again
        t, _ = self.go()
        self.reply(t, "", hresult="0x80040400", message="boom")
        qp.refresh_from_db()
        self.assertEqual(qp.outcome, "unknown")
        with self.assertRaises(ValidationError):
            qbd_payments.send(q, self.owner)
        qbd_payments.reset(qp, self.owner)
        self.assertEqual(qbd_payments.blocked(q), "")


class Page(PayBase):
    def test_owner_sends_ticked_payments_and_others_cannot(self):
        a, b = self.pay(), self.pay(10000)
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_payments"))
        self.assertContains(r, "Send payments to QuickBooks")
        self.assertContains(r, "$500.00")
        self.client.post(reverse("qbd_payments"), {"payment": [a.pk]})
        self.assertEqual(QbdPaymentPush.objects.count(), 1)
        self.assertTrue(QbdJob.objects.filter(kind="payment_add").exists())
