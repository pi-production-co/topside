"""Tests: Subcontractor work orders sent to QuickBooks Desktop as purchase orders (core/qbd_sub_orders.py). Design: docs/DESIGN_QBD_SUBCONTRACTOR_POS.md."""
# ruff: noqa
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from .. import qbd, qbd_sub_orders, qbd_settings
from ..models import QbdJob, QbdMatch, QbdRecord, QbdSubOrderPush, SubWorkOrder, Subcontractor
from .test_qbd import HCP, QbdBase, rs


def rec(i, kind, name, detail="", active=True):
    return QbdRecord.objects.create(kind=kind, list_id=f"L{i}-1", full_name=name, name=name.split(":")[-1], detail=detail, active=active)


class Base(QbdBase):
    def setUp(self):
        super().setUp()
        self.vendor = rec(1, "vendor", "Gonzalez Roofing Crew")
        self.cust = rec(2, "customer", "Smith, Pat:Re-roof 2026.10.02")
        self.labor = rec(3, "item", "Subcontractor Labor", "Service")
        self.sub = Subcontractor.objects.create(company="Gonzalez Crew LLC")
        QbdMatch.objects.create(subcontractor=self.sub, record=self.vendor, how="manual", confirmed=True)
        QbdMatch.objects.create(job=self.job1, record=self.cust, how="exact", confirmed=True)
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=False, writes_allowed=True, company_file="", refresh_hours=0)
        qbd_settings.save(self.owner, {"po_sub_item": str(self.labor.pk)})

    def mk(self, status="accepted", po="7001", squares="30", rate=40000, **kw):
        return SubWorkOrder.objects.create(job=self.job1, subcontractor=self.sub, scope="Tear off and install", agreed_squares=Decimal(squares), rate_per_square_cents=rate,
                                           status=status, po_number=po, **kw)


class Rules(Base):
    def test_a_good_accepted_work_order_is_ready_and_the_request_is_exact(self):
        w = self.mk(po_schedule="Mon 10/19 and Tue 10/20", po_breakdown="26 squares 7 pitch or less\n4 squares steep", po_notes="WATCH THE DOG")
        self.assertEqual(qbd_sub_orders.blocked(w), "")
        body = qbd_sub_orders.body_for(w, 9, qbd.link())
        self.assertIn('<PurchaseOrderAddRq requestID="9"><PurchaseOrderAdd><VendorRef><ListID>L1-1</ListID></VendorRef>', body)
        self.assertIn(f"<TxnDate>{timezone.localdate().isoformat()}</TxnDate><RefNumber>7001</RefNumber><Memo>Made by Topside: subcontractor work for job ", body)
        self.assertIn("<ItemRef><ListID>L3-1</ListID></ItemRef><Desc>Tear off and install\n26 squares 7 pitch or less\n4 squares steep\nInstall dates: Mon 10/19 and Tue 10/20</Desc>", body)
        self.assertIn("<Quantity>30</Quantity><Rate>400.00</Rate><Amount>12000.00</Amount><CustomerRef><ListID>L2-1</ListID></CustomerRef>", body)
        self.assertNotIn("WATCH THE DOG", body)                              # the crew's note stays in Topside
        order = [body.index(t) for t in ("<VendorRef>", "<TxnDate>", "<RefNumber>", "<Memo>", "<PurchaseOrderLineAdd>")]
        self.assertEqual(order, sorted(order))

    def test_a_typed_po_total_that_differs_goes_as_quantity_one(self):
        w = self.mk(po_total_cents=1150000)
        body = qbd_sub_orders.body_for(w, 1, qbd.link())
        self.assertIn("<Quantity>1</Quantity><Rate>11500.00</Rate><Amount>11500.00</Amount>", body)
        self.assertEqual(qbd_sub_orders.total_cents(w), 1150000)

    def test_a_po_total_equal_to_squares_times_rate_still_sends_squares(self):
        w = self.mk(po_total_cents=1200000)
        self.assertIn("<Quantity>30</Quantity><Rate>400.00</Rate>", qbd_sub_orders.body_for(w, 1, qbd.link()))

    def test_an_offer_nobody_accepted_waits(self):
        self.assertEqual(qbd_sub_orders.blocked(self.mk(status="offered")), "Not accepted yet.")
        for s in ("in_progress", "complete", "paid"):
            self.assertEqual(qbd_sub_orders.blocked(self.mk(status=s, po=f"7{s[:2]}")), "")

    def test_each_missing_piece_has_its_own_plain_reason(self):
        w = self.mk()
        QbdMatch.objects.filter(subcontractor=self.sub).delete()
        self.assertIn("is not matched to a QuickBooks vendor", qbd_sub_orders.blocked(w))
        QbdMatch.objects.create(subcontractor=self.sub, record=self.vendor, how="manual", confirmed=True)
        QbdMatch.objects.filter(job=self.job1).delete()
        self.assertEqual(qbd_sub_orders.blocked(w), "The job is not matched to a QuickBooks customer:job.")
        QbdMatch.objects.create(job=self.job1, record=self.cust, how="exact", confirmed=True)
        lk = qbd.link()
        lk.po_sub_item = None
        lk.save()
        self.assertIn("No item is chosen for subcontractor labor", qbd_sub_orders.blocked(w))

    def test_no_total_and_a_long_po_number_and_old_history_are_blocked(self):
        self.assertIn("no total", qbd_sub_orders.blocked(self.mk(squares="0", rate=0, po="7010")))
        self.assertIn("longer than", qbd_sub_orders.blocked(self.mk(po="123456789012")))
        old = self.mk(po="7011")
        SubWorkOrder.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=60))
        old.refresh_from_db()
        self.assertEqual(qbd_sub_orders.blocked(old, timezone.localdate() - timedelta(days=14)), "Made before the start date.")


class Sending(Base):
    def go(self):
        t = self.login()[0]
        return t, self.send(t, HCP)

    def test_writes_off_means_nothing_is_queued_and_no_po_number_is_used(self):
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        w = self.mk(po="")
        with self.assertRaises(ValidationError):
            qbd_sub_orders.send(w, self.owner)
        self.assertFalse(QbdJob.objects.exists())
        self.assertFalse(QbdSubOrderPush.objects.exists())
        w.refresh_from_db()
        self.assertEqual(w.po_number, "")

    def test_a_missing_po_number_is_claimed_when_sending(self):
        w = self.mk(po="")
        push = qbd_sub_orders.send(w, self.owner)
        w.refresh_from_db()
        self.assertTrue(w.po_number.isdigit())
        self.assertEqual(push.ref_number, w.po_number)

    def test_full_round_trip_and_never_twice(self):
        w = self.mk()
        push = qbd_sub_orders.send(w, self.owner)
        self.assertEqual((push.outcome, push.amount_cents), ("waiting", 1200000))
        with self.assertRaises(ValidationError):
            qbd_sub_orders.send(w, self.owner)
        t, req = self.go()
        self.assertIn("PurchaseOrderAddRq", req)
        self.reply(t, rs("PurchaseOrderAdd", "<PurchaseOrderRet><TxnID>PO-SUB</TxnID><EditSequence>5</EditSequence><RefNumber>7001</RefNumber>"
                                              "<PurchaseOrderLineRet><TxnLineID>LN-1</TxnLineID><ItemRef><ListID>L3-1</ListID></ItemRef><Quantity>30</Quantity><Rate>400.00</Rate><Amount>12000.00</Amount></PurchaseOrderLineRet></PurchaseOrderRet>"))
        push.refresh_from_db()
        self.assertEqual((push.outcome, push.txn_id, push.ref_number), ("posted", "PO-SUB", "7001"))
        self.assertEqual(push.line_info()[0]["id"], "LN-1")
        with self.assertRaises(ValidationError):
            qbd_sub_orders.send(w, self.owner)
        self.assertEqual(QbdJob.objects.filter(kind="sub_po_add").count(), 1)
        self.assertIn("In QuickBooks as PO 7001", qbd_sub_orders.status_text(w))

    def test_a_change_after_sending_is_noticed_but_never_pushed(self):
        w = self.mk()
        qbd_sub_orders.send(w, self.owner)
        t, _ = self.go()
        self.reply(t, rs("PurchaseOrderAdd", "<PurchaseOrderRet><TxnID>PO-SUB</TxnID><RefNumber>7001</RefNumber></PurchaseOrderRet>"))
        w = SubWorkOrder.objects.get(pk=w.pk)
        w.agreed_squares = Decimal("32")
        w.save()
        self.assertIn("Changed since it was sent", qbd_sub_orders.status_text(w))
        self.assertEqual(QbdJob.objects.filter(kind="sub_po_add").count(), 1)

    def test_quickbooks_saying_no_can_be_tried_again_but_a_silent_failure_cannot(self):
        w = self.mk()
        qbd_sub_orders.send(w, self.owner)
        t, _ = self.go()
        self.reply(t, rs("PurchaseOrderAdd", "", code="3140", msg="Reference to Vendor is invalid"))
        p = QbdSubOrderPush.objects.get(work_order=w)
        self.assertEqual(p.outcome, "refused")
        self.assertIn("3140", p.error)
        self.assertIn("QuickBooks did not make it", qbd_sub_orders.status_text(w))
        qbd_sub_orders.send(w, self.owner)
        t, _ = self.go()
        self.reply(t, "", hresult="0x80040400", message="boom")
        p.refresh_from_db()
        self.assertEqual(p.outcome, "unknown")
        with self.assertRaises(ValidationError):
            qbd_sub_orders.send(w, self.owner)
        qbd_sub_orders.reset(p, self.owner)
        self.assertEqual(qbd_sub_orders.blocked(w), "")

    def test_an_answer_with_no_transaction_id_is_not_taken_as_success(self):
        w = self.mk()
        qbd_sub_orders.send(w, self.owner)
        t, _ = self.go()
        self.reply(t, rs("PurchaseOrderAdd", "<PurchaseOrderRet><RefNumber>7001</RefNumber></PurchaseOrderRet>"))
        self.assertNotEqual(QbdSubOrderPush.objects.get(work_order=w).outcome, "posted")

    def test_only_a_refused_or_unknown_send_can_be_reset(self):
        push = qbd_sub_orders.send(self.mk(), self.owner)
        with self.assertRaises(ValidationError):
            qbd_sub_orders.reset(push, self.owner)


class Pages(Base):
    def test_the_page_lists_ready_and_waiting_work_orders_for_everyone_who_may_look(self):
        self.mk()
        self.mk(status="offered", po="7002")
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_orders"))
        self.assertContains(r, "Subcontractor work orders")
        self.assertContains(r, 'name="sub"')
        self.assertContains(r, "Gonzalez Crew LLC")
        self.assertContains(r, "Send the ticked work orders")

    def test_the_owner_sends_a_ticked_work_order_and_an_office_login_cannot(self):
        w = self.mk()
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("qbd_orders"), {"action": "sub_send", "sub": [w.pk]}).status_code, 403)
        self.client.force_login(self.owner)
        r = self.client.post(reverse("qbd_orders"), {"action": "sub_send", "sub": [w.pk]}, follow=True)
        self.assertContains(r, "1 subcontractor purchase order queued")
        self.assertEqual(QbdSubOrderPush.objects.get(work_order=w).outcome, "waiting")

    def test_a_blocked_work_order_says_why_and_nothing_is_queued(self):
        w = self.mk(status="offered")
        self.client.force_login(self.owner)
        r = self.client.post(reverse("qbd_orders"), {"action": "sub_send", "sub": [w.pk]}, follow=True)
        self.assertContains(r, "Not accepted yet.")
        self.assertFalse(QbdSubOrderPush.objects.exists())

    def test_the_work_order_page_shows_its_quickbooks_status(self):
        w = self.mk()
        qbd_sub_orders.send(w, self.owner)
        self.client.force_login(self.owner)
        r = self.client.get(reverse("admin:core_subworkorder_change", args=[w.pk]))
        self.assertContains(r, "On its way to QuickBooks.")

    def test_material_orders_still_have_their_own_send_button_and_lists(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_orders"))
        self.assertContains(r, 'id="qo-ready"')
        self.assertContains(r, 'id="qo-sub-ready"')
