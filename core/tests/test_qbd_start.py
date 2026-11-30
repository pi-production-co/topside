"""Tests: the saved QuickBooks start date, "entered by hand", and nothing waiting unseen (r371, docs/DESIGN_QBD_START_DATE.md)."""
# ruff: noqa
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from .. import attention, qbd, qbd_payments, qbd_payouts, qbd_start
from ..models import ChangeLog, MaterialOrder, MaterialOrderLine, Payment, QbdPaymentPush, QbdPush, StripePayout, SubWorkOrder, Subcontractor, Supplier
from .test_r307 import PayBase


class StartBase(PayBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.client.force_login(self.owner)

    def start(self, days_ago):
        lk = qbd.link(); lk.start_on = self.today - timedelta(days=days_ago); lk.save()

    def clerk(self):
        u, _ = get_user_model().objects.get_or_create(username="clerk", defaults={"email": "c@example.com", "is_staff": True})
        return u

    def logged(self, text):
        return any(text in c.get("new", "") for log in ChangeLog.objects.filter(model="qbdlink") for c in log.changes)


class StartDate(StartBase):
    def test_the_page_date_is_the_box_then_the_saved_date_then_the_old_window(self):
        self.assertEqual(qbd_start.page_since(""), self.today - timedelta(days=14))
        self.assertEqual(qbd_start.page_since("", fallback_days=30), self.today - timedelta(days=30))
        self.start(90)
        self.assertEqual(qbd_start.page_since("nonsense"), self.today - timedelta(days=90))
        self.assertEqual(qbd_start.page_since("2026-01-02").isoformat(), "2026-01-02")

    def test_saving_it_is_for_owners_checked_and_logged(self):
        with self.assertRaises(PermissionDenied):
            qbd_start.save_start(self.clerk(), "2026-01-01")
        with self.assertRaises(ValidationError):
            qbd_start.save_start(self.owner, "next tuesday")
        with self.assertRaises(ValidationError):
            qbd_start.save_start(self.owner, (self.today + timedelta(days=1)).isoformat())
        self.assertTrue(qbd_start.save_start(self.owner, "2026-01-05"))
        self.assertFalse(qbd_start.save_start(self.owner, "2026-01-05"))               # no change, nothing logged twice
        self.assertEqual(qbd.link().start_on.isoformat(), "2026-01-05")
        self.assertTrue(self.logged("QuickBooks start date: none -> Jan 5, 2026"))
        self.assertTrue(qbd_start.save_start(self.owner, ""))
        self.assertIsNone(qbd.link().start_on)

    def test_the_settings_page_saves_it_without_touching_the_other_choices(self):
        before = qbd.link().invoice_item_id
        r = self.client.post(reverse("qbd_settings"), {"action": "start", "start_on": (self.today - timedelta(days=40)).isoformat()})
        self.assertEqual(r.status_code, 302)
        lk = qbd.link()
        self.assertEqual(lk.start_on, self.today - timedelta(days=40))
        self.assertEqual(lk.invoice_item_id, before)
        page = self.client.get(reverse("qbd_settings"))
        self.assertContains(page, 'id="qs-start"')
        self.assertContains(page, (self.today - timedelta(days=40)).isoformat())

    def test_the_suggestion_is_the_first_thing_sent(self):
        QbdPush.objects.filter(invoice=self.inv1).update(posted_at=timezone.now() - timedelta(days=20))
        self.assertEqual(qbd_start.suggested_start(), self.today - timedelta(days=20))


class NothingDropsOff(StartBase):
    """The bug: a payment not sent within 14 days used to vanish from the page and from its "not ready" summary."""

    def test_an_old_payment_stays_listed_once_there_is_a_start_date(self):
        old = self.pay(received_at=self.today - timedelta(days=20))
        r = self.client.get(reverse("qbd_payments"))
        self.assertEqual(r.context["ready_total"], 0)                                    # no start date: the old 14 days
        self.assertContains(r, 'id="qbd-no-start"')
        self.start(60)
        r = self.client.get(reverse("qbd_payments"))
        self.assertEqual([row["payment"].pk for row in r.context["ready"]], [old.pk])
        self.assertEqual([w["id"] for w in r.context["waiting_rows"]], [old.pk])
        self.assertNotContains(r, 'id="qbd-no-start"')

    def test_looking_before_the_start_date_warns(self):
        self.start(10)
        r = self.client.get(reverse("qbd_payments") + "?since=" + (self.today - timedelta(days=30)).isoformat())
        self.assertContains(r, 'id="qbd-before-start"')

    def test_waiting_means_due_and_not_settled(self):
        self.start(60)
        ready = self.pay()
        self.pay(provider="quickbooks", provider_ref="x")                                 # came from QuickBooks: never waiting
        sent = self.pay(); QbdPaymentPush.objects.create(payment=sent, outcome="posted", txn_id="T")
        going = self.pay(); QbdPaymentPush.objects.create(payment=going, outcome="waiting")
        stuck = self.pay(); QbdPaymentPush.objects.create(payment=stuck, outcome="unknown")
        rows, total = qbd_start.waiting_rows("payment", qbd_start.page_since(""))
        self.assertEqual(sorted(r["id"] for r in rows), sorted([ready.pk, stuck.pk]))
        self.assertEqual(total, 2)
        self.assertIn("never confirmed", next(r["why"] for r in rows if r["id"] == stuck.pk))

    def test_each_page_shows_its_waiting_list(self):
        self.start(60)
        for name, box in (("qbd_invoices", "qw-invoice"), ("qbd_payments", "qw-payment"), ("qbd_payouts", "qw-payout"), ("qbd_orders", "qw-order"), ("qbd_orders", "qw-sub")):
            self.assertContains(self.client.get(reverse(name)), f'id="{box}"', msg_prefix=name)


class ByHand(StartBase):
    def mark(self, kind, pk, **extra):
        return self.client.post(reverse("qbd_by_hand"), {"kind": kind, "id": pk, "confirm": "1", **extra})

    def test_a_payment_entered_by_hand_is_never_sent_and_can_be_put_back(self):
        p = self.pay()
        with self.assertRaises(ValidationError):
            qbd_start.mark_by_hand("payment", p.pk, self.owner, checked=False)          # the tick is required
        self.assertEqual(self.mark("payment", p.pk).status_code, 302)
        p.refresh_from_db()
        self.assertEqual(p.qbd_push.outcome, "manual")
        self.assertEqual(qbd_payments.blocked(p), "Entered by hand in QuickBooks.")
        with self.assertRaises(ValidationError):
            qbd_payments.send(p, self.owner)
        self.assertEqual(qbd_start.waiting_rows("payment", self.today - timedelta(days=1))[1], 0)
        self.assertEqual([d["id"] for d in qbd_start.by_hand_rows("payment")], [p.pk])
        self.assertTrue(self.logged("marked as entered by hand"))
        self.client.post(reverse("qbd_by_hand"), {"kind": "payment", "id": p.pk, "action": "undo"})
        self.assertFalse(QbdPaymentPush.objects.filter(payment=p).exists())
        self.assertEqual(qbd_payments.blocked(Payment.objects.get(pk=p.pk)), "")
        self.assertTrue(self.logged("no longer marked"))

    def test_only_owners_and_only_what_is_not_already_there(self):
        p = self.pay()
        with self.assertRaises(PermissionDenied):
            qbd_start.mark_by_hand("payment", p.pk, self.clerk(), checked=True)
        self.client.force_login(self.clerk())
        self.assertEqual(self.mark("payment", p.pk).status_code, 403)
        self.client.force_login(self.owner)
        QbdPaymentPush.objects.create(payment=p, outcome="posted", txn_id="T")
        with self.assertRaisesMessage(ValidationError, "already in QuickBooks"):
            qbd_start.mark_by_hand("payment", p.pk, self.owner, checked=True)
        with self.assertRaises(ValidationError):
            qbd_start.undo_by_hand("payment", p.pk, self.owner)                         # undo is only for "entered by hand"
        self.assertEqual(self.client.get(reverse("qbd_by_hand")).status_code, 405)

    def test_one_that_never_got_an_answer_can_be_marked_once_found_in_quickbooks(self):
        p = self.pay()
        QbdPaymentPush.objects.create(payment=p, outcome="unknown")
        qbd_start.mark_by_hand("payment", p.pk, self.owner, checked=True)
        push = QbdPaymentPush.objects.get(payment=p)
        self.assertEqual((push.outcome, push.job_id), ("manual", None))                 # the Web Connector's late answer can no longer touch it

    def test_every_kind_can_be_marked_and_put_back(self):
        sup = Supplier.objects.create(name="ABC Supply")
        order = MaterialOrder.objects.create(job=self.job1, supplier=sup, status="placed", placed_at=timezone.now(), po_number="P100")
        MaterialOrderLine.objects.create(order=order, description="Shingles", quantity=10)
        sub = Subcontractor.objects.create(company="Ace Roofing Crew")
        wo = SubWorkOrder.objects.create(job=self.job1, subcontractor=sub, scope="Install", status="accepted", agreed_squares=10)
        payout = StripePayout.objects.create(po_id="po_1", arrived_on=self.today, amount_cents=1000, lines=[])
        inv = self.make()
        for kind, pk in (("invoice", inv.pk), ("payment", self.pay().pk), ("payout", payout.pk), ("order", order.pk), ("sub", wo.pk)):
            label = qbd_start.mark_by_hand(kind, pk, self.owner, checked=True)
            self.assertIn(label, [d["label"] for d in qbd_start.by_hand_rows(kind)], kind)
            rec = qbd_start.RECORD_MODELS[kind].objects.get(pk=pk)
            self.assertEqual(qbd_start.kind(kind).blocked(rec, None, qbd.link()), "Entered by hand in QuickBooks.", kind)
            qbd_start.undo_by_hand(kind, pk, self.owner)
            self.assertEqual(qbd_start.by_hand_rows(kind), [], kind)
        self.assertEqual(StripePayout.objects.get(pk=payout.pk).outcome, "")
        from .. import qbd_orders, qbd_sub_orders
        qbd_start.mark_by_hand("order", order.pk, self.owner, checked=True)
        qbd_start.mark_by_hand("sub", wo.pk, self.owner, checked=True)
        self.assertIn("Entered by hand", qbd_orders.status_text(MaterialOrder.objects.get(pk=order.pk)))
        self.assertIn("Entered by hand", qbd_sub_orders.status_text(SubWorkOrder.objects.get(pk=wo.pk)))

    def test_a_payout_holding_a_hand_entered_payment_is_held_for_hand_entry(self):
        lk = qbd.link(); lk.bank_account = self.und; lk.fee_account = self.und; lk.save()
        p = self.pay(method="card", provider="stripe", provider_ref="pi_1")
        payout = StripePayout.objects.create(po_id="po_9", arrived_on=self.today, amount_cents=48500,
                                             lines=[{"id": "txn_1", "type": "charge", "gross": 50000, "fee": 1500, "net": 48500, "pi": "pi_1"}])
        qbd_start.mark_by_hand("payment", p.pk, self.owner, checked=True)
        why = qbd_payouts.blocked(payout)
        self.assertIn("was entered by hand in QuickBooks", why)
        self.assertIn("Enter the deposit by hand too", why)


class DashboardAlert(StartBase):
    def test_counts_what_waited_more_than_three_days(self):
        self.start(30)
        self.pay(received_at=self.today - timedelta(days=1))                              # too new to mention
        old = self.pay(received_at=self.today - timedelta(days=5))
        n, url, parts = qbd_start.alert()
        self.assertEqual((n, url, parts), (1, reverse("qbd_payments"), ["1 payment"]))
        qbd_start.mark_by_hand("payment", old.pk, self.owner, checked=True)
        self.assertEqual(qbd_start.alert()[0], 0)

    def test_quiet_while_changes_to_quickbooks_are_off(self):
        self.start(30)
        self.pay(received_at=self.today - timedelta(days=5))
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        self.assertEqual(qbd_start.alert()[0], 0)

    def test_owners_see_it_on_the_dashboard(self):
        self.start(30)
        self.pay(received_at=self.today - timedelta(days=5))
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, "waited more than 3 days to go to QuickBooks")
        self.assertContains(r, reverse("qbd_payments"))
        self.assertTrue(any(i["key"] == "qbd_waiting" for i in attention.build_attention(r.context["d"], schedule=False, pipeline=False, money=False, time_clock=False, quickbooks=True)))
        self.assertFalse(any(i["key"] == "qbd_waiting" for i in attention.build_attention(r.context["d"], schedule=False, pipeline=False, money=False, time_clock=False, quickbooks=False)))
