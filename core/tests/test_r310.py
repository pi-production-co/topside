"""Tests: Stripe payouts become one QuickBooks deposit (r310)."""
# ruff: noqa
from datetime import date
from unittest import mock

from django.core.exceptions import ValidationError
from django.urls import reverse

from .. import qbd, qbd_payouts, stripe_pay
from ..models import Payment, QbdJob, QbdPaymentPush, QbdPush, StripePayout
from .test_qbd import HCP, rs
from .test_r298 import rec
from .test_r307 import PayBase


class Base(PayBase):
    def setUp(self):
        super().setUp()
        self.bank = rec(6, "account", "Checking", "Bank")
        self.fee = rec(7, "account", "Stripe Fees", "Expense")
        lk = qbd.link(); lk.bank_account, lk.fee_account = self.bank, self.fee; lk.save()
        self.p1 = self.pay(50000, method="card", provider="stripe", provider_ref="pi_1", reference="Stripe pi_1")
        self.p2 = self.pay(20000, method="ach", provider="stripe", provider_ref="pi_2", reference="Stripe pi_2")
        QbdPaymentPush.objects.create(payment=self.p1, outcome="posted", txn_id="PAY-1")
        QbdPaymentPush.objects.create(payment=self.p2, outcome="posted", txn_id="PAY-2")
        # $500 card costs $14.80 (2.9% + 30c), $200 bank transfer $1.60 (0.8%)
        self.po = StripePayout.objects.create(po_id="po_1", arrived_on=date.today(), amount_cents=70000 - 1480 - 160, lines=[
            {"id": "txn_1", "type": "charge", "gross": 50000, "fee": 1480, "net": 48520, "pi": "pi_1"},
            {"id": "txn_2", "type": "payment", "gross": 20000, "fee": 160, "net": 19840, "pi": "pi_2"}])


class Rules(Base):
    def test_a_clean_payout_is_ready_and_the_deposit_is_exact(self):
        self.assertEqual(qbd_payouts.blocked(self.po), "")
        body = qbd_payouts.body_for(self.po, 5, qbd.link())
        self.assertIn('<DepositAddRq requestID="5"><DepositAdd><TxnDate>', body)
        self.assertIn("<DepositToAccountRef><ListID>L6-1</ListID></DepositToAccountRef><Memo>Made by Topside: Stripe payout po_1</Memo>", body)
        self.assertIn("<DepositLineAdd><PaymentTxnID>PAY-1</PaymentTxnID></DepositLineAdd><DepositLineAdd><PaymentTxnID>PAY-2</PaymentTxnID></DepositLineAdd>", body)
        self.assertIn("<AccountRef><ListID>L7-1</ListID></AccountRef><Memo>Stripe processing fees</Memo><Amount>-16.40</Amount>", body)
        order = [body.index(t) for t in ("<TxnDate>", "<DepositToAccountRef>", "<Memo>", "<DepositLineAdd>")]
        self.assertEqual(order, sorted(order))

    def test_each_reason_for_holding_a_payout(self):
        po = self.po
        po.lines = po.lines + [{"id": "t3", "type": "refund", "gross": -100, "fee": 0, "net": -100, "pi": ""}]
        self.assertIn("refund", qbd_payouts.blocked(po))
        po.lines = [{"id": "t", "type": "charge", "gross": 100, "fee": 3, "net": 97, "pi": "pi_unknown"}]
        self.assertIn("no record", qbd_payouts.blocked(po))
        po.lines = [{"id": "t", "type": "charge", "gross": 49999, "fee": 1, "net": 49998, "pi": "pi_1"}]
        self.assertIn("recorded $500.00", qbd_payouts.blocked(po))
        self.po.refresh_from_db()
        QbdPaymentPush.objects.filter(payment=self.p1).update(outcome="waiting")
        self.assertIn("not in QuickBooks yet", qbd_payouts.blocked(self.po))
        QbdPaymentPush.objects.filter(payment=self.p1).update(outcome="posted")
        StripePayout.objects.filter(pk=self.po.pk).update(amount_cents=1)
        self.po.refresh_from_db()
        self.assertIn("do not add up", qbd_payouts.blocked(self.po))
        lk = qbd.link(); lk.fee_account = None; lk.save()
        self.assertIn("fees account", qbd_payouts.blocked(self.po))

    def test_a_payment_cannot_ride_in_two_deposits(self):
        other = StripePayout.objects.create(po_id="po_2", arrived_on=date.today(), amount_cents=48520, outcome="posted", lines=[{"id": "x", "type": "charge", "gross": 50000, "fee": 1480, "net": 48520, "pi": "pi_1"}])
        self.assertIn("another deposit", qbd_payouts.blocked(self.po))


class Sending(Base):
    def go(self):
        t = self.login()[0]
        return t, self.send(t, HCP)

    def test_round_trip_never_twice_and_refusal_can_retry(self):
        qbd_payouts.send(self.po, self.owner)
        with self.assertRaises(ValidationError):
            qbd_payouts.send(self.po, self.owner)
        t, req = self.go()
        self.assertIn("DepositAddRq", req)
        self.reply(t, rs("DepositAdd", "<DepositRet><TxnID>DEP-1</TxnID></DepositRet>"))
        self.po.refresh_from_db()
        self.assertEqual((self.po.outcome, self.po.txn_id), ("posted", "DEP-1"))
        with self.assertRaises(ValidationError):
            qbd_payouts.send(self.po, self.owner)

    def test_refused_then_silent(self):
        qbd_payouts.send(self.po, self.owner)
        t, _ = self.go()
        self.reply(t, rs("DepositAdd", "", code="3140", msg="bad ref"))
        self.po.refresh_from_db()
        self.assertEqual(self.po.outcome, "refused")
        qbd_payouts.send(self.po, self.owner)
        t, _ = self.go()
        self.reply(t, "", hresult="0x80040400", message="boom")
        self.po.refresh_from_db()
        self.assertEqual(self.po.outcome, "unknown")
        with self.assertRaises(ValidationError):
            qbd_payouts.send(self.po, self.owner)
        qbd_payouts.reset(self.po, self.owner)
        self.assertEqual(qbd_payouts.blocked(self.po), "")


class FromStripe(Base):
    def test_refresh_reads_payouts_and_their_lines(self):
        StripePayout.objects.all().delete()
        def fake(method, path, data=None):
            if path.startswith("/payouts"):
                return {"data": [{"id": "po_9", "amount": 48520, "arrival_date": 1794000000, "type": "bank_account"}], "has_more": False}
            return {"data": [{"id": "txn_a", "type": "charge", "amount": 50000, "fee": 1480, "net": 48520, "source": {"payment_intent": "pi_1"}}], "has_more": False}
        with mock.patch.object(stripe_pay, "_api", side_effect=fake):
            made, changed = qbd_payouts.refresh(date(2026, 1, 1))
        self.assertEqual((made, changed), (1, 0))
        po = StripePayout.objects.get(po_id="po_9")
        self.assertEqual(po.lines, [{"id": "txn_a", "type": "charge", "gross": 50000, "fee": 1480, "net": 48520, "pi": "pi_1"}])
        with mock.patch.object(stripe_pay, "_api", side_effect=fake):
            self.assertEqual(qbd_payouts.refresh(date(2026, 1, 1)), (0, 1))          # a second look updates, never duplicates

    def test_page_lists_and_sends(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_payouts") + "?since=2020-01-01")
        self.assertContains(r, "po_1")
        self.assertContains(r, "Ready")
        self.client.post(reverse("qbd_payouts"), {"payout": [self.po.pk], "since": "2020-01-01"})
        self.assertTrue(QbdJob.objects.filter(kind="deposit_add").exists())
