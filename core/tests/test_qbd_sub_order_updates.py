"""Tests: changing a subcontractor work order's purchase order that is already in QuickBooks (core/qbd_sub_order_updates.py)."""
# ruff: noqa
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from .. import qbd, qbd_sub_order_updates as upd_mod, qbd_sub_orders
from ..models import QbdJob, QbdOrderUpdate, QbdSubOrderPush, SubWorkOrder
from .test_qbd import HCP, rs
from .test_qbd_sub_orders import Base

SENT = ("<PurchaseOrderRet><TxnID>PO-SUB</TxnID><EditSequence>1</EditSequence><RefNumber>7001</RefNumber>"
        "<PurchaseOrderLineRet><TxnLineID>LN-1</TxnLineID><ItemRef><ListID>L3-1</ListID></ItemRef><Desc>Tear off and install</Desc><Quantity>30</Quantity><Rate>400.00</Rate><Amount>12000.00</Amount>"
        "<CustomerRef><ListID>L2-1</ListID></CustomerRef></PurchaseOrderLineRet></PurchaseOrderRet>")


def fresh(edit="9", vendor="L1-1", closed=False, full=False, linked=False, received="0", lines=None):
    lines = lines if lines is not None else [("LN-1", "L3-1", "30", "400.00")]
    out = (f"<PurchaseOrderRet><TxnID>PO-SUB</TxnID><EditSequence>{edit}</EditSequence><VendorRef><ListID>{vendor}</ListID></VendorRef><RefNumber>7001</RefNumber>"
           f"<IsManuallyClosed>{'true' if closed else 'false'}</IsManuallyClosed><IsFullyReceived>{'true' if full else 'false'}</IsFullyReceived>")
    if linked:
        out += "<LinkedTxn><TxnID>BILL-1</TxnID><TxnType>Bill</TxnType></LinkedTxn>"
    for lid, item, qty, rate in lines:
        out += (f"<PurchaseOrderLineRet><TxnLineID>{lid}</TxnLineID><ItemRef><ListID>{item}</ListID></ItemRef><Quantity>{qty}</Quantity><Rate>{rate}</Rate>"
                f"<ReceivedQuantity>{received}</ReceivedQuantity><CustomerRef><ListID>L2-1</ListID></CustomerRef></PurchaseOrderLineRet>")
    return out + "</PurchaseOrderRet>"


MODDED = SENT.replace("<EditSequence>1<", "<EditSequence>10<").replace("<Quantity>30<", "<Quantity>32<").replace("12000.00", "12800.00")


class UpdBase(Base):
    def sent(self, **kw):
        w = self.mk(**kw)
        qbd_sub_orders.send(w, self.owner)
        t = self.login()[0]
        self.send(t, HCP)
        self.reply(t, rs("PurchaseOrderAdd", SENT))
        return SubWorkOrder.objects.get(pk=w.pk)

    def changed(self, squares="32", **kw):
        w = self.sent(**kw)
        w.agreed_squares = Decimal(squares)
        w.save()
        return SubWorkOrder.objects.get(pk=w.pk)

    def run_update(self, w, answer):
        upd = upd_mod.request_update(w, self.owner)
        t = self.login()[0]
        req = self.send(t, HCP)
        self.assertIn("PurchaseOrderQueryRq", req)
        self.assertIn("<TxnID>PO-SUB</TxnID>", req)
        self.reply(t, answer)
        return upd, t, self.send(t)


class Asking(UpdBase):
    def test_an_unchanged_work_order_has_nothing_to_update(self):
        self.assertEqual(upd_mod.blocked(self.sent()), "Nothing has changed since it was sent.")

    def test_a_changed_one_can_be_updated_only_by_an_owner(self):
        w = self.changed()
        self.assertEqual(upd_mod.blocked(w), "")
        with self.assertRaises(PermissionDenied):
            upd_mod.request_update(w, self.office)
        self.assertFalse(QbdOrderUpdate.objects.exists())

    def test_never_sent_or_not_yet_in_quickbooks_cannot(self):
        w = self.mk()
        self.assertIn("never sent", upd_mod.blocked(w))
        qbd_sub_orders.send(w, self.owner)
        self.assertEqual(upd_mod.blocked(SubWorkOrder.objects.get(pk=w.pk)), "It is not in QuickBooks yet.")

    def test_one_update_at_a_time_and_switched_off_changes_stop_it(self):
        w = self.changed()
        upd_mod.request_update(w, self.owner)
        with self.assertRaises(ValidationError):
            upd_mod.request_update(w, self.owner)
        QbdOrderUpdate.objects.all().delete()
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        self.assertEqual(upd_mod.blocked(w), "Changes to QuickBooks are switched off.")

    def test_the_before_and_after_shows_the_line_and_the_total(self):
        d = upd_mod.describe(self.changed(squares="32"), QbdSubOrderPush.objects.get())
        self.assertEqual(d["count"], 2)
        self.assertEqual(d["header"][0], {"label": "Total", "old": "$12,000.00", "new": "$12,800.00"})
        self.assertIn("quantity 30 at $400.00", d["lines"][0]["old"])
        self.assertIn("quantity 32 at $400.00", d["lines"][0]["new"])


class TheTwoSteps(UpdBase):
    def test_read_first_then_change_the_one_line_with_the_fresh_edit_sequence(self):
        w = self.changed()
        upd, t, req = self.run_update(w, rs("PurchaseOrderQuery", fresh(edit="9")))
        upd.refresh_from_db()
        self.assertEqual((upd.outcome, upd.stage), ("waiting", "change"))
        self.assertIn("<PurchaseOrderModRq", req)
        self.assertIn("<TxnID>PO-SUB</TxnID><EditSequence>9</EditSequence>", req)
        self.assertIn("<TxnLineID>LN-1</TxnLineID><ItemRef><ListID>L3-1</ListID></ItemRef><Desc>Tear off and install</Desc><Quantity>32</Quantity><Rate>400.00</Rate><Amount>12800.00</Amount>", req)
        self.assertNotIn("<VendorRef>", req)
        self.reply(t, rs("PurchaseOrderMod", MODDED))
        upd.refresh_from_db()
        push = QbdSubOrderPush.objects.get()
        self.assertEqual((upd.outcome, push.edit_sequence, push.amount_cents), ("posted", "10", 1280000))
        text = qbd_sub_orders.status_text(SubWorkOrder.objects.get(pk=w.pk))
        self.assertIn("In QuickBooks as PO 7001", text)
        self.assertNotIn("Changed since", text)
        self.assertEqual(upd_mod.blocked(SubWorkOrder.objects.get(pk=w.pk)), "Nothing has changed since it was sent.")

    def test_a_typed_total_goes_as_quantity_one(self):
        w = self.sent()
        w.po_total_cents = 1150000
        w.save()
        _, t, req = self.run_update(SubWorkOrder.objects.get(pk=w.pk), rs("PurchaseOrderQuery", fresh()))
        self.assertIn("<Quantity>1</Quantity><Rate>11500.00</Rate><Amount>11500.00</Amount>", req)

    def test_the_item_stays_what_quickbooks_has_even_if_the_setting_moved(self):
        from ..models import QbdRecord
        w = self.changed()
        other = QbdRecord.objects.create(kind="item", list_id="L8-1", full_name="Other labor", name="Other labor", detail="Service")
        lk = qbd.link()
        lk.po_sub_item = other
        lk.save()
        _, t, req = self.run_update(w, rs("PurchaseOrderQuery", fresh()))
        self.assertIn("<ItemRef><ListID>L3-1</ListID></ItemRef>", req)
        self.assertNotIn("L8-1", req)


class Refusals(UpdBase):
    def refused(self, answer, expect):
        w = self.changed()
        upd, t, req = self.run_update(w, answer)
        upd.refresh_from_db()
        self.assertEqual(req, "")
        self.assertEqual(upd.outcome, "refused")
        self.assertIn(expect, upd.error)
        self.assertIn("by hand", upd.error)
        self.assertFalse(QbdJob.objects.filter(kind="po_mod").exists())

    def test_closed(self):
        self.refused(rs("PurchaseOrderQuery", fresh(closed=True)), "closed")

    def test_fully_received(self):
        self.refused(rs("PurchaseOrderQuery", fresh(full=True)), "fully received")

    def test_partly_received(self):
        self.refused(rs("PurchaseOrderQuery", fresh(received="3")), "received")

    def test_a_bill_is_linked(self):
        self.refused(rs("PurchaseOrderQuery", fresh(linked=True)), "linked")

    def test_another_vendor(self):
        self.refused(rs("PurchaseOrderQuery", fresh(vendor="L99-1")), "vendor")

    def test_a_second_line_or_a_different_line_id(self):
        self.refused(rs("PurchaseOrderQuery", fresh(lines=[("LN-1", "L3-1", "30", "400.00"), ("LN-2", "L5-1", "1", "10.00")])), "lines")
        self.refused(rs("PurchaseOrderQuery", fresh(lines=[("LN-9", "L3-1", "30", "400.00")])), "lines")

    def test_the_item_changed_in_quickbooks(self):
        self.refused(rs("PurchaseOrderQuery", fresh(lines=[("LN-1", "L5-1", "30", "400.00")])), "item")

    def test_gone_from_quickbooks(self):
        self.refused(rs("PurchaseOrderQuery", ""), "could not find")

    def test_quickbooks_not_finding_it_is_a_safe_refusal(self):
        w = self.changed()
        upd, t, req = self.run_update(w, rs("PurchaseOrderQuery", "", code="3120", msg="Object not found"))
        upd.refresh_from_db()
        self.assertEqual(upd.outcome, "refused")
        self.assertIn("Nothing was changed", upd.error)
        self.assertEqual(upd_mod.blocked(SubWorkOrder.objects.get(pk=w.pk)), "")


class WhenTheChangeFails(UpdBase):
    def test_quickbooks_refusing_is_safe_to_try_again(self):
        w = self.changed()
        upd, t, req = self.run_update(w, rs("PurchaseOrderQuery", fresh()))
        self.reply(t, rs("PurchaseOrderMod", "", code="3200", msg="The provided edit sequence is out-of-date"))
        upd.refresh_from_db()
        self.assertEqual(upd.outcome, "refused")
        self.assertEqual(QbdSubOrderPush.objects.get().edit_sequence, "1")
        self.assertEqual(upd_mod.blocked(w), "")

    def test_no_answer_must_be_looked_at_before_trying_again(self):
        w = self.changed()
        upd, t, req = self.run_update(w, rs("PurchaseOrderQuery", fresh()))
        self.reply(t, "", hresult="0x80040400", message="boom")
        upd.refresh_from_db()
        self.assertEqual(upd.outcome, "unknown")
        self.assertIn("never got an answer", upd_mod.blocked(w))
        upd_mod.reset(upd, self.owner)
        self.assertEqual(upd_mod.blocked(w), "")

    def test_an_answer_without_a_transaction_is_not_success(self):
        w = self.changed()
        upd, t, req = self.run_update(w, rs("PurchaseOrderQuery", fresh()))
        self.reply(t, rs("PurchaseOrderMod", "<PurchaseOrderRet><RefNumber>7001</RefNumber></PurchaseOrderRet>"))
        upd.refresh_from_db()
        self.assertNotEqual(upd.outcome, "posted")
        self.assertEqual(QbdSubOrderPush.objects.get().edit_sequence, "1")

    def test_changes_switched_off_between_read_and_change_stop_it(self):
        w = self.changed()
        upd = upd_mod.request_update(w, self.owner)
        t = self.login()[0]
        self.send(t, HCP)
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        self.reply(t, rs("PurchaseOrderQuery", fresh()))
        upd.refresh_from_db()
        self.assertEqual(upd.outcome, "refused")
        self.assertFalse(QbdJob.objects.filter(kind="po_mod").exists())


class Pages(UpdBase):
    def test_a_changed_work_order_shows_the_link_to_owners(self):
        w = self.changed()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_orders"))
        self.assertContains(r, "Changed since it was sent.")
        self.assertContains(r, reverse("qbd_sub_order_update", args=[w.pk]))

    def test_the_confirmation_page_shows_before_and_after_and_queues_nothing(self):
        w = self.changed()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_sub_order_update", args=[w.pk]))
        self.assertContains(r, "What would change")
        self.assertContains(r, "$12,800.00")
        self.assertContains(r, "qou-go")
        self.assertFalse(QbdOrderUpdate.objects.exists())

    def test_confirming_queues_the_read_and_an_office_login_is_refused(self):
        w = self.changed()
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("qbd_sub_order_update", args=[w.pk])).status_code, 403)
        self.client.force_login(self.owner)
        r = self.client.post(reverse("qbd_sub_order_update", args=[w.pk]), follow=True)
        self.assertContains(r, "Update queued")
        self.assertEqual(QbdJob.objects.filter(kind="po_check").count(), 1)
        self.assertContains(self.client.get(reverse("qbd_orders")), "Update on its way to QuickBooks.")

    def test_a_refusal_is_shown_in_words(self):
        w = self.changed()
        self.run_update(w, rs("PurchaseOrderQuery", fresh(closed=True)))
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("qbd_orders")), "Not updated: The purchase order is closed in QuickBooks.")

    def test_the_work_order_page_tells_it_can_be_updated(self):
        w = self.changed()
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("admin:core_subworkorder_change", args=[w.pk])), "Changed since it was sent")
