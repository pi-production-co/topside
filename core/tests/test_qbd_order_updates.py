"""Tests: changing a Material order's purchase order that is already in QuickBooks (core/qbd_order_updates.py). Design: docs/DESIGN_QBD_PURCHASE_ORDER_UPDATES.md."""
# ruff: noqa
from datetime import date
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from .. import qbd, qbd_order_updates, qbd_orders
from ..models import MaterialOrder, MaterialOrderLine, QbdJob, QbdMatch, QbdOrderPush, QbdOrderUpdate
from .test_qbd import HCP, rs
from .test_qbd_orders import Base, rec

SENT = ("<PurchaseOrderRet><TxnID>PO-1</TxnID><EditSequence>1</EditSequence><RefNumber>4521</RefNumber>"
        "<PurchaseOrderLineRet><TxnLineID>LN-A</TxnLineID><ItemRef><ListID>L3-1</ListID></ItemRef><Desc>Landmark shingles</Desc><Quantity>30</Quantity></PurchaseOrderLineRet>"
        "<PurchaseOrderLineRet><TxnLineID>LN-B</TxnLineID><ItemRef><ListID>L4-1</ListID></ItemRef><Desc>Felt</Desc><Quantity>2</Quantity></PurchaseOrderLineRet></PurchaseOrderRet>")


def fresh(edit="9", vendor="L1-1", closed=False, full=False, linked=False, lines=None, received="0"):
    """What QuickBooks answers when asked for the purchase order now."""
    lines = lines if lines is not None else [("LN-A", "L3-1", "30", ""), ("LN-B", "L4-1", "2", "")]
    out = (f"<PurchaseOrderRet><TxnID>PO-1</TxnID><EditSequence>{edit}</EditSequence><VendorRef><ListID>{vendor}</ListID></VendorRef><RefNumber>4521</RefNumber>"
           f"<IsManuallyClosed>{'true' if closed else 'false'}</IsManuallyClosed><IsFullyReceived>{'true' if full else 'false'}</IsFullyReceived>")
    if linked:
        out += "<LinkedTxn><TxnID>BILL-1</TxnID><TxnType>ItemReceipt</TxnType></LinkedTxn>"
    for lid, item, qty, rate in lines:
        out += (f"<PurchaseOrderLineRet><TxnLineID>{lid}</TxnLineID><ItemRef><ListID>{item}</ListID></ItemRef><Desc>x</Desc><Quantity>{qty}</Quantity>"
                f"<ReceivedQuantity>{received}</ReceivedQuantity>" + (f"<Rate>{rate}</Rate>" if rate else "") + "<CustomerRef><ListID>L2-1</ListID></CustomerRef></PurchaseOrderLineRet>")
    return out + "</PurchaseOrderRet>"


MODDED = ("<PurchaseOrderRet><TxnID>PO-1</TxnID><EditSequence>10</EditSequence><RefNumber>4521</RefNumber>"
          "<PurchaseOrderLineRet><TxnLineID>LN-A</TxnLineID><ItemRef><ListID>L3-1</ListID></ItemRef><Desc>Landmark shingles</Desc><Quantity>32</Quantity></PurchaseOrderLineRet>"
          "<PurchaseOrderLineRet><TxnLineID>LN-B</TxnLineID><ItemRef><ListID>L4-1</ListID></ItemRef><Desc>Felt</Desc><Quantity>2</Quantity></PurchaseOrderLineRet></PurchaseOrderRet>")


class UpdBase(Base):
    def sent(self, **kw):
        o = self.order(**kw)
        qbd_orders.send(o, self.owner)
        t = self.login()[0]
        self.send(t, HCP)
        self.reply(t, rs("PurchaseOrderAdd", SENT))
        return MaterialOrder.objects.get(pk=o.pk)

    def changed(self, qty=32, **kw):
        o = self.sent(**kw)
        ln = o.lines.order_by("pk").first()
        ln.quantity = qty
        ln.save()
        return MaterialOrder.objects.get(pk=o.pk)

    def run_update(self, o, answer):
        """Ask for the update, run the read with `answer`, and return (ticket, the next request QuickBooks would be sent, or '')."""
        upd = qbd_order_updates.request_update(o, self.owner)
        t = self.login()[0]
        req = self.send(t, HCP)
        self.assertIn("PurchaseOrderQueryRq", req)
        self.assertIn("<TxnID>PO-1</TxnID>", req)
        self.reply(t, answer)
        return upd, t, self.send(t)


class Asking(UpdBase):
    def test_an_unchanged_order_has_nothing_to_update(self):
        o = self.sent()
        self.assertEqual(qbd_order_updates.blocked(o), "Nothing has changed since it was sent.")

    def test_a_changed_order_can_be_updated_but_only_by_an_owner(self):
        o = self.changed()
        self.assertEqual(qbd_order_updates.blocked(o), "")
        with self.assertRaises(PermissionDenied):
            qbd_order_updates.request_update(o, self.office)
        self.assertFalse(QbdOrderUpdate.objects.exists())

    def test_an_order_never_sent_or_not_yet_in_quickbooks_cannot(self):
        o = self.order()
        self.assertIn("never sent", qbd_order_updates.blocked(o))
        qbd_orders.send(o, self.owner)
        self.assertEqual(qbd_order_updates.blocked(MaterialOrder.objects.get(pk=o.pk)), "It is not in QuickBooks yet.")

    def test_a_cancelled_order_and_switched_off_changes_stop_it(self):
        o = self.changed()
        MaterialOrder.objects.filter(pk=o.pk).update(status="cancelled")
        self.assertIn("no longer placed", qbd_order_updates.blocked(MaterialOrder.objects.get(pk=o.pk)))
        MaterialOrder.objects.filter(pk=o.pk).update(status="placed")
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        self.assertEqual(qbd_order_updates.blocked(MaterialOrder.objects.get(pk=o.pk)), "Changes to QuickBooks are switched off.")

    def test_only_one_update_at_a_time(self):
        o = self.changed()
        qbd_order_updates.request_update(o, self.owner)
        with self.assertRaises(ValidationError):
            qbd_order_updates.request_update(o, self.owner)
        self.assertEqual(QbdOrderUpdate.objects.count(), 1)

    def test_the_before_and_after_names_what_changed(self):
        o = self.sent(delivery_date=date(2026, 11, 20))
        first = o.lines.order_by("pk").first()
        first.quantity = 32
        first.save()
        MaterialOrderLine.objects.create(order=o, price_book_item=self.pb_felt, description="Drip edge", quantity=5)
        second = o.lines.order_by("pk")[1]
        second.delete()
        o.delivery_date = date(2026, 11, 24)
        o.save()
        d = qbd_order_updates.describe(MaterialOrder.objects.get(pk=o.pk), o.qbd_push)
        states = [r["state"] for r in d["lines"]]
        self.assertEqual(sorted(states), ["added", "changed", "removed"])
        self.assertEqual(d["header"][0]["old"], "2026-11-20")
        self.assertEqual(d["header"][0]["new"], "2026-11-24")
        changed = next(r for r in d["lines"] if r["state"] == "changed")
        self.assertIn("quantity 30", changed["old"])
        self.assertIn("quantity 32", changed["new"])
        self.assertEqual(d["count"], 4)


class TheTwoSteps(UpdBase):
    def test_read_first_then_change_with_the_fresh_edit_sequence_and_every_line(self):
        o = self.changed()
        upd, t, req = self.run_update(o, rs("PurchaseOrderQuery", fresh(edit="9")))
        upd.refresh_from_db()
        self.assertEqual((upd.outcome, upd.stage), ("waiting", "change"))
        self.assertIn("<PurchaseOrderModRq", req)
        self.assertIn("<TxnID>PO-1</TxnID><EditSequence>9</EditSequence>", req)           # the fresh one, not the 1 saved when it was sent
        self.assertIn("<TxnLineID>LN-A</TxnLineID><ItemRef><ListID>L3-1</ListID></ItemRef><Desc>Landmark shingles</Desc><Quantity>32</Quantity>", req)
        self.assertIn("<TxnLineID>LN-B</TxnLineID>", req)                                  # unchanged lines are sent again, or QuickBooks would delete them
        self.assertNotIn("<VendorRef>", req)
        self.reply(t, rs("PurchaseOrderMod", MODDED))
        upd.refresh_from_db()
        push = QbdOrderPush.objects.get(order=o)
        self.assertEqual(upd.outcome, "posted")
        self.assertEqual(push.edit_sequence, "10")
        self.assertEqual(push.line_info()[0]["qty"], "32")
        text = qbd_orders.status_text(MaterialOrder.objects.get(pk=o.pk))
        self.assertIn("In QuickBooks as PO 4521", text)
        self.assertNotIn("Changed since", text)                                            # "changed since sent" clears
        self.assertEqual(qbd_order_updates.blocked(MaterialOrder.objects.get(pk=o.pk)), "Nothing has changed since it was sent.")

    def test_a_new_line_is_minus_one_and_a_removed_line_is_left_out(self):
        o = self.sent()
        o.lines.order_by("pk")[1].delete()                                                  # felt taken off
        MaterialOrderLine.objects.create(order=o, price_book_item=self.pb_felt, description="Drip edge", quantity=5)
        _, t, req = self.run_update(MaterialOrder.objects.get(pk=o.pk), rs("PurchaseOrderQuery", fresh()))
        self.assertIn("<TxnLineID>LN-A</TxnLineID>", req)
        self.assertNotIn("LN-B", req)
        self.assertIn("<TxnLineID>-1</TxnLineID>", req)
        self.assertIn("Drip edge", req)

    def test_a_delivery_date_goes_as_expected_date(self):
        o = self.changed()
        o.delivery_date = date(2026, 12, 1)
        o.save()
        _, t, req = self.run_update(MaterialOrder.objects.get(pk=o.pk), rs("PurchaseOrderQuery", fresh()))
        self.assertIn("<ExpectedDate>2026-12-01</ExpectedDate>", req)
        self.assertLess(req.index("<ExpectedDate>"), req.index("<PurchaseOrderLineMod>"))

    def test_a_price_the_accountant_put_on_an_unpriced_line_is_kept(self):
        o = self.changed(qty=40)
        _, t, req = self.run_update(o, rs("PurchaseOrderQuery", fresh(lines=[("LN-A", "L3-1", "30", "32.50"), ("LN-B", "L4-1", "2", "")])))
        self.assertIn("<Quantity>40</Quantity><Rate>32.50</Rate><Amount>1300.00</Amount>", req)

    def test_a_price_typed_in_topside_wins(self):
        o = self.sent()
        ln = o.lines.order_by("pk").first()
        ln.quantity, ln.unit_cost_cents = 31, 4000
        ln.save()
        _, t, req = self.run_update(MaterialOrder.objects.get(pk=o.pk), rs("PurchaseOrderQuery", fresh(lines=[("LN-A", "L3-1", "30", "32.50"), ("LN-B", "L4-1", "2", "")])))
        self.assertIn("<Quantity>31</Quantity><Rate>40.00</Rate><Amount>1240.00</Amount>", req)


class Refusals(UpdBase):
    def refused(self, answer, expect, **kw):
        o = self.changed(**kw)
        upd, t, req = self.run_update(o, answer)
        upd.refresh_from_db()
        self.assertEqual(req, "")                                                           # no change was queued
        self.assertEqual(upd.outcome, "refused")
        self.assertIn(expect, upd.error)
        self.assertIn("by hand", upd.error)
        self.assertFalse(QbdJob.objects.filter(kind="po_mod").exists())
        return upd

    def test_closed(self):
        self.refused(rs("PurchaseOrderQuery", fresh(closed=True)), "closed")

    def test_fully_received(self):
        self.refused(rs("PurchaseOrderQuery", fresh(full=True)), "fully received")

    def test_partly_received(self):
        self.refused(rs("PurchaseOrderQuery", fresh(received="5")), "received")

    def test_a_bill_or_receipt_is_linked(self):
        self.refused(rs("PurchaseOrderQuery", fresh(linked=True)), "linked")

    def test_another_vendor(self):
        self.refused(rs("PurchaseOrderQuery", fresh(vendor="L99-1")), "vendor")

    def test_a_line_added_in_quickbooks(self):
        self.refused(rs("PurchaseOrderQuery", fresh(lines=[("LN-A", "L3-1", "30", ""), ("LN-B", "L4-1", "2", ""), ("LN-C", "L5-1", "1", "")])), "added")

    def test_a_line_taken_off_in_quickbooks(self):
        self.refused(rs("PurchaseOrderQuery", fresh(lines=[("LN-A", "L3-1", "30", "")])), "taken off")

    def test_a_line_re_pointed_to_another_item(self):
        self.refused(rs("PurchaseOrderQuery", fresh(lines=[("LN-A", "L5-1", "30", ""), ("LN-B", "L4-1", "2", "")])), "item")

    def test_the_purchase_order_is_gone(self):
        self.refused(rs("PurchaseOrderQuery", ""), "could not find")

    def test_quickbooks_not_finding_it_is_a_safe_refusal(self):
        o = self.changed()
        upd, t, req = self.run_update(o, rs("PurchaseOrderQuery", "", code="3120", msg="Object not found"))
        upd.refresh_from_db()
        self.assertEqual(upd.outcome, "refused")
        self.assertIn("3120", upd.error)
        self.assertIn("Nothing was changed", upd.error)

    def test_a_refused_update_can_be_asked_for_again(self):
        o = self.changed()
        self.run_update(o, rs("PurchaseOrderQuery", fresh(closed=True)))
        self.assertEqual(qbd_order_updates.blocked(MaterialOrder.objects.get(pk=o.pk)), "")


class WhenTheChangeFails(UpdBase):
    def test_quickbooks_refusing_the_change_is_safe_to_try_again(self):
        o = self.changed()
        upd, t, req = self.run_update(o, rs("PurchaseOrderQuery", fresh()))
        self.reply(t, rs("PurchaseOrderMod", "", code="3200", msg="The provided edit sequence is out-of-date"))
        upd.refresh_from_db()
        self.assertEqual(upd.outcome, "refused")
        self.assertIn("3200", upd.error)
        self.assertEqual(QbdOrderPush.objects.get(order=o).edit_sequence, "1")             # nothing was recorded as changed
        self.assertEqual(qbd_order_updates.blocked(MaterialOrder.objects.get(pk=o.pk)), "")

    def test_no_answer_to_the_change_must_be_looked_at_before_trying_again(self):
        o = self.changed()
        upd, t, req = self.run_update(o, rs("PurchaseOrderQuery", fresh()))
        self.reply(t, "", hresult="0x80040400", message="boom")
        upd.refresh_from_db()
        self.assertEqual(upd.outcome, "unknown")
        self.assertIn("never got an answer", qbd_order_updates.blocked(MaterialOrder.objects.get(pk=o.pk)))
        qbd_order_updates.reset(upd, self.owner)
        self.assertEqual(qbd_order_updates.blocked(MaterialOrder.objects.get(pk=o.pk)), "")

    def test_an_answer_without_a_transaction_is_not_taken_as_success(self):
        o = self.changed()
        upd, t, req = self.run_update(o, rs("PurchaseOrderQuery", fresh()))
        self.reply(t, rs("PurchaseOrderMod", "<PurchaseOrderRet><RefNumber>4521</RefNumber></PurchaseOrderRet>"))
        upd.refresh_from_db()
        self.assertNotEqual(upd.outcome, "posted")
        self.assertEqual(QbdOrderPush.objects.get(order=o).edit_sequence, "1")

    def test_changes_switched_off_between_the_read_and_the_change_stop_it(self):
        o = self.changed()
        upd = qbd_order_updates.request_update(o, self.owner)
        t = self.login()[0]
        self.send(t, HCP)
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        self.reply(t, rs("PurchaseOrderQuery", fresh()))
        upd.refresh_from_db()
        self.assertEqual(upd.outcome, "refused")
        self.assertFalse(QbdJob.objects.filter(kind="po_mod").exists())

    def test_only_an_unanswered_update_can_be_reset(self):
        o = self.changed()
        upd = qbd_order_updates.request_update(o, self.owner)
        with self.assertRaises(ValidationError):
            qbd_order_updates.reset(upd, self.owner)


class Pages(UpdBase):
    def test_a_changed_order_shows_an_update_link_to_owners_only(self):
        o = self.changed()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_orders"))
        self.assertContains(r, "Changed since it was sent.")
        self.assertContains(r, reverse("qbd_order_update", args=[o.pk]))
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("qbd_orders")).status_code, 403)          # the whole page is for the people who may see QuickBooks jobs
        self.assertEqual(self.client.get(reverse("qbd_order_update", args=[o.pk])).status_code, 403)

    def test_the_confirmation_page_shows_before_and_after_and_queues_nothing_until_confirmed(self):
        o = self.changed()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_order_update", args=[o.pk]))
        self.assertContains(r, "What would change")
        self.assertContains(r, "quantity 30")
        self.assertContains(r, "quantity 32")
        self.assertContains(r, "qou-go")
        self.assertFalse(QbdOrderUpdate.objects.exists())
        self.assertFalse(QbdJob.objects.filter(kind="po_check").exists())

    def test_confirming_queues_the_read_and_an_office_login_is_refused(self):
        o = self.changed()
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("qbd_order_update", args=[o.pk])).status_code, 403)
        self.client.force_login(self.owner)
        r = self.client.post(reverse("qbd_order_update", args=[o.pk]), follow=True)
        self.assertContains(r, "Update queued")
        self.assertEqual(QbdJob.objects.filter(kind="po_check").count(), 1)
        self.assertContains(self.client.get(reverse("qbd_orders")), "Update on its way to QuickBooks.")

    def test_a_refusal_is_shown_in_words_on_the_page(self):
        o = self.changed()
        self.run_update(o, rs("PurchaseOrderQuery", fresh(closed=True)))
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("qbd_orders")), "Not updated: The purchase order is closed in QuickBooks.")

    def test_an_unchanged_order_has_nothing_to_confirm(self):
        o = self.sent()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_order_update", args=[o.pk]))
        self.assertContains(r, "Nothing has changed since it was sent.")
        self.assertNotContains(r, "qou-go")
