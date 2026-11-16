"""Tests: Material orders sent to QuickBooks Desktop as purchase orders (core/qbd_orders.py). Design: docs/DESIGN_QBD_PURCHASE_ORDERS.md."""
# ruff: noqa
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from .. import qbd, qbd_match, qbd_orders, qbo_import
from ..models import (MaterialOrder, MaterialOrderLine, PriceBookItem, QbdJob, QbdMatch, QbdOrderPush, QbdRecord, Supplier)
from .test_qbd import HCP, QbdBase, rs


def rec(i, kind, name, detail="", active=True):
    return QbdRecord.objects.create(kind=kind, list_id=f"L{i}-1", full_name=name, name=name.split(":")[-1], detail=detail, active=active)


class Base(QbdBase):
    def setUp(self):
        super().setUp()
        self.vendor = rec(1, "vendor", "Ridge Supply")
        self.cust = rec(2, "customer", "Smith, Pat:Re-roof 2026.10.02")
        self.i_shingle = rec(3, "item", "Shingles:Landmark", "NonInventory")
        self.i_felt = rec(4, "item", "Underlayment:Felt", "NonInventory")
        self.i_other = rec(5, "item", "Other Materials", "NonInventory")
        self.supplier = Supplier.objects.create(name="Ridge Supply Co")
        QbdMatch.objects.create(supplier=self.supplier, record=self.vendor, how="manual", confirmed=True)
        QbdMatch.objects.create(job=self.job1, record=self.cust, how="exact", confirmed=True)
        self.pb_shingle = PriceBookItem.objects.create(name="Landmark shingles", category="shingle", unit="bundle", qbd_item=self.i_shingle)
        self.pb_felt = PriceBookItem.objects.create(name="Felt", category="underlayment", unit="roll", qbd_item=self.i_felt)
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=False, writes_allowed=True, company_file="", refresh_hours=0)

    def order(self, lines=None, status="placed", po="4521", **kw):
        o = MaterialOrder.objects.create(job=self.job1, supplier=self.supplier, status=status, placed_at=timezone.now(), po_number=po, **kw)
        for pb, qty, cost, desc in (lines if lines is not None else [(self.pb_shingle, 30, 0, ""), (self.pb_felt, 2, 0, "")]):
            MaterialOrderLine.objects.create(order=o, price_book_item=pb, description=desc, quantity=qty, unit_cost_cents=cost)
        return o


class Rules(Base):
    def test_a_good_unpriced_order_is_ready_and_the_request_is_exact(self):
        o = self.order(delivery_date=date(2026, 11, 20))
        self.assertEqual(qbd_orders.blocked(o), "")
        body = qbd_orders.body_for(o, 9, qbd.link())
        self.assertIn('<PurchaseOrderAddRq requestID="9"><PurchaseOrderAdd><VendorRef><ListID>L1-1</ListID></VendorRef>', body)
        self.assertIn("<RefNumber>4521</RefNumber><ExpectedDate>2026-11-20</ExpectedDate><Memo>Made by Topside: materials for job ", body)
        self.assertIn("<ItemRef><ListID>L3-1</ListID></ItemRef><Desc>Landmark shingles</Desc><Quantity>30</Quantity><CustomerRef><ListID>L2-1</ListID></CustomerRef>", body)
        self.assertIn("<ItemRef><ListID>L4-1</ListID></ItemRef><Desc>Felt</Desc><Quantity>2</Quantity><CustomerRef>", body)
        self.assertNotIn("<Rate>", body)
        self.assertNotIn("<Amount>", body)                                  # unpriced: a quantity only
        order = [body.index(t) for t in ("<VendorRef>", "<TxnDate>", "<RefNumber>", "<ExpectedDate>", "<Memo>", "<PurchaseOrderLineAdd>")]
        self.assertEqual(order, sorted(order))                              # QuickBooks insists on this element order

    def test_priced_lines_carry_rate_and_amount_and_the_total_is_remembered(self):
        o = self.order(lines=[(self.pb_shingle, 30, 3250, ""), (self.pb_felt, 2, 0, "")])
        body = qbd_orders.body_for(o, 1, qbd.link())
        self.assertIn("<Quantity>30</Quantity><Rate>32.50</Rate><Amount>975.00</Amount><CustomerRef>", body)
        self.assertIn("<Quantity>2</Quantity><CustomerRef>", body)           # the unpriced line next to it stays unpriced
        self.assertEqual(qbd_orders.priced_total_cents(o), 97500)

    def test_a_fractional_quantity_and_odd_characters_are_sent_safely(self):
        o = self.order(lines=[(self.pb_shingle, Decimal("2.5"), 0, 'Ridge <cap> & "starter"'), ])
        body = qbd_orders.body_for(o, 1, qbd.link())
        self.assertIn("<Quantity>2.5</Quantity>", body)
        self.assertIn("Ridge &lt;cap&gt; &amp; \"starter\" (bundle)" if False else "Ridge &lt;cap&gt; &amp; \"starter\"", body)
        self.assertNotIn("<cap>", body)

    def test_color_and_unit_are_added_to_the_line_text(self):
        o = self.order(lines=[(self.pb_shingle, 3, 0, "Landmark")])
        ln = o.lines.get()
        ln.color, ln.unit = "Moire Black", "bundle"
        ln.save()
        self.assertEqual(qbd_orders.line_text(ln), "Landmark - Moire Black (bundle)")

    def test_each_reason_for_holding_back(self):
        lk = qbd.link()
        self.assertIn("Not placed", qbd_orders.blocked(self.order(status="draft")))
        came = self.order(); came.source_ref = "1234"; came.save()
        self.assertIn("came from QuickBooks", qbd_orders.blocked(came))
        self.assertIn("longer than 11", qbd_orders.blocked(self.order(po="123456789012")))
        self.assertIn("Nothing on the order", qbd_orders.blocked(self.order(lines=[])))
        self.assertIn("no quantity", qbd_orders.blocked(self.order(lines=[(self.pb_felt, 0, 0, "")])))
        old = self.order(); old.placed_at = timezone.now() - timedelta(days=60); old.save()
        self.assertIn("before the start", qbd_orders.blocked(old, since=timezone.localdate() - timedelta(days=14)))

    def test_the_supplier_must_be_matched_to_an_active_vendor_and_a_suggestion_does_not_count(self):
        o = self.order()
        QbdMatch.objects.filter(supplier=self.supplier).delete()
        self.assertIn("not matched to a QuickBooks vendor", qbd_orders.blocked(o))
        QbdMatch.objects.create(supplier=self.supplier, record=self.vendor, confirmed=False)
        self.assertIn("not matched to a QuickBooks vendor", qbd_orders.blocked(o))
        QbdMatch.objects.all().filter(supplier=self.supplier).delete()
        QbdMatch.objects.create(supplier=self.supplier, record=self.vendor, confirmed=True)
        self.assertEqual(qbd_orders.blocked(o), "")
        self.vendor.active = False; self.vendor.save()
        self.assertIn("not matched to a QuickBooks vendor", qbd_orders.blocked(self.order()))

    def test_the_job_must_be_matched_to_a_customer_job(self):
        o = self.order()
        QbdMatch.objects.filter(job=self.job1).delete()
        self.assertIn("job is not matched", qbd_orders.blocked(o))

    def test_every_line_needs_a_quickbooks_item(self):
        loose = PriceBookItem.objects.create(name="Drip edge", category="flashing")
        o = self.order(lines=[(self.pb_shingle, 3, 0, ""), (loose, 5, 0, "")])
        why = qbd_orders.blocked(o)
        self.assertIn('"Drip edge" is not matched to a QuickBooks item', why)
        self.pb_shingle.qbd_item = self.i_shingle; self.pb_shingle.save()
        self.i_felt.active = False; self.i_felt.save()                      # an item QuickBooks made inactive is as good as none
        self.assertIn('"Felt" is not matched', qbd_orders.blocked(self.order()))

    def test_typed_in_lines_use_the_catch_all_item_or_hold_the_order_back(self):
        o = self.order(lines=[(self.pb_shingle, 3, 0, ""), (None, 4, 0, "Special flashing")])
        self.assertIn('"Special flashing" is typed in', qbd_orders.blocked(o))
        lk = qbd.link(); lk.po_item = self.i_other; lk.save()
        self.assertEqual(qbd_orders.blocked(o), "")
        self.assertIn("<ItemRef><ListID>L5-1</ListID></ItemRef><Desc>Special flashing</Desc>", qbd_orders.body_for(o, 1, qbd.link()))

    def test_prices_are_not_required(self):
        self.assertEqual(qbd_orders.blocked(self.order(lines=[(self.pb_shingle, 30, 0, "")])), "")


class Sending(Base):
    def go(self):
        t = self.login()[0]
        return t, self.send(t, HCP)

    def test_writes_off_means_nothing_is_queued_and_no_po_number_is_used(self):
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        o = self.order(po="")
        with self.assertRaises(ValidationError):
            qbd_orders.send(o, self.owner)
        self.assertFalse(QbdJob.objects.exists())
        self.assertFalse(QbdOrderPush.objects.exists())
        o.refresh_from_db()
        self.assertEqual(o.po_number, "")                                  # the claim was rolled back with everything else

    def test_a_missing_po_number_is_claimed_when_sending(self):
        o = self.order(po="")
        push = qbd_orders.send(o, self.owner)
        o.refresh_from_db()
        self.assertTrue(o.po_number.isdigit())
        self.assertEqual(push.ref_number, o.po_number)
        self.assertIn(f"<RefNumber>{o.po_number}</RefNumber>", QbdJob.objects.get(pk=push.job_id).body)

    def test_full_round_trip_and_never_twice(self):
        o = self.order(lines=[(self.pb_shingle, 30, 1000, ""), (self.pb_felt, 2, 0, "")])
        push = qbd_orders.send(o, self.owner)
        self.assertEqual((push.outcome, push.amount_cents), ("waiting", 30000))
        with self.assertRaises(ValidationError):
            qbd_orders.send(o, self.owner)                                  # on its way: refused
        t, req = self.go()
        self.assertIn("PurchaseOrderAddRq", req)
        self.reply(t, rs("PurchaseOrderAdd", "<PurchaseOrderRet><TxnID>PO-ABC</TxnID><EditSequence>77</EditSequence><RefNumber>4521</RefNumber></PurchaseOrderRet>"))
        push.refresh_from_db()
        self.assertEqual((push.outcome, push.txn_id, push.edit_sequence, push.ref_number), ("posted", "PO-ABC", "77", "4521"))
        with self.assertRaises(ValidationError):
            qbd_orders.send(o, self.owner)                                  # in QuickBooks: refused
        self.assertEqual(QbdJob.objects.filter(kind="po_add").count(), 1)

    def test_quickbooks_saying_no_can_be_tried_again_but_a_silent_failure_cannot(self):
        o = self.order()
        qbd_orders.send(o, self.owner)
        t, _ = self.go()
        self.reply(t, rs("PurchaseOrderAdd", "", code="3140", msg="Reference to Vendor is invalid"))
        p = QbdOrderPush.objects.get(order=o)
        self.assertEqual(p.outcome, "refused")
        self.assertIn("3140", p.error)
        qbd_orders.send(o, self.owner)                                      # known not made: allowed again
        t, _ = self.go()
        self.reply(t, "", hresult="0x80040400", message="boom")             # no real answer: unknown
        p.refresh_from_db()
        self.assertEqual(p.outcome, "unknown")
        with self.assertRaises(ValidationError):
            qbd_orders.send(o, self.owner)
        qbd_orders.reset(p, self.owner)                                     # a person looked: not there
        self.assertEqual(qbd_orders.blocked(o), "")

    def test_an_answer_with_no_transaction_id_is_not_taken_as_success(self):
        o = self.order()
        qbd_orders.send(o, self.owner)
        t, _ = self.go()
        self.reply(t, rs("PurchaseOrderAdd", "<PurchaseOrderRet><RefNumber>4521</RefNumber></PurchaseOrderRet>"))
        self.assertNotEqual(QbdOrderPush.objects.get(order=o).outcome, "posted")

    def test_switching_changes_off_stops_a_queued_order_before_it_is_sent(self):
        o = self.order()
        qbd_orders.send(o, self.owner)
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=False, writes_allowed=False, company_file="", refresh_hours=0)
        t, req = self.go()
        self.assertEqual(req, "")
        self.assertEqual(QbdOrderPush.objects.get(order=o).outcome, "refused")

    def test_only_a_refused_or_unknown_send_can_be_reset(self):
        o = self.order()
        push = qbd_orders.send(o, self.owner)
        with self.assertRaises(ValidationError):
            qbd_orders.reset(push, self.owner)


class Changes(Base):
    def sent(self, **kw):
        o = self.order(**kw)
        push = qbd_orders.send(o, self.owner)
        t = self.login()[0]
        self.send(t, HCP)
        self.reply(t, rs("PurchaseOrderAdd", "<PurchaseOrderRet><TxnID>PO-1</TxnID><EditSequence>1</EditSequence><RefNumber>4521</RefNumber></PurchaseOrderRet>"))
        return o

    def test_status_text_follows_the_order(self):
        o = self.order()
        self.assertEqual(qbd_orders.status_text(o), "")
        qbd_orders.send(o, self.owner)
        o = MaterialOrder.objects.get(pk=o.pk)
        self.assertEqual(qbd_orders.status_text(o), "On its way to QuickBooks.")

    def test_prices_arriving_later_are_not_a_change_but_a_real_edit_is(self):
        o = self.sent()
        o = MaterialOrder.objects.get(pk=o.pk)
        self.assertIn("In QuickBooks as PO 4521", qbd_orders.status_text(o))
        self.assertNotIn("Changed", qbd_orders.status_text(o))
        ln = o.lines.first(); ln.unit_cost_cents = 4100; ln.save()          # the supplier's price comes back
        self.assertNotIn("Changed", qbd_orders.status_text(MaterialOrder.objects.get(pk=o.pk)))
        ln.quantity = 31; ln.save()                                         # a quantity really changed
        self.assertIn("Changed since it was sent", qbd_orders.status_text(MaterialOrder.objects.get(pk=o.pk)))

    def test_the_order_page_shows_the_quickbooks_line(self):
        o = self.sent()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("admin:core_materialorder_change", args=[o.pk]))
        self.assertContains(r, "qb-po-status")
        self.assertContains(r, "In QuickBooks as PO 4521")


class Matching(Base):
    def test_suppliers_can_be_matched_by_hand(self):
        other = Supplier.objects.create(name="ABC Roofing Sply")
        rec(10, "vendor", "ABC Supply Co.")
        rec(11, "vendor", "ABC Supply Branch 2")
        with self.assertRaises(ValidationError):
            qbd_match.pick("supplier", other.pk, "ABC", self.owner)         # two fit: it says which
        target, r = qbd_match.pick("supplier", other.pk, "ABC Supply Co", self.owner)
        self.assertEqual(r.full_name, "ABC Supply Co.")
        m = QbdMatch.objects.get(supplier=other)
        self.assertEqual((m.how, m.confirmed), ("manual", True))
        qbd_match.pick("supplier", other.pk, "Branch 2", self.owner)       # picking again replaces it
        self.assertEqual(QbdMatch.objects.filter(supplier=other).count(), 1)

    def test_only_an_owner_matches_and_only_vendors_are_offered(self):
        other = Supplier.objects.create(name="Whoever")
        with self.assertRaises(PermissionDenied):
            qbd_match.pick("supplier", other.pk, "Ridge", self.office)
        with self.assertRaises(ValidationError):
            qbd_match.pick("supplier", other.pk, "Smith", self.owner)      # a customer's name is no vendor

    def test_suggestions_exact_and_close_and_the_same_name_button(self):
        PriceBookItem.objects.create(name="Shingles:Landmark", category="shingle")
        PriceBookItem.objects.create(name="Underlayment Felt", category="underlayment")
        rows = {r["item"].name: r for r in qbd_orders.materials("todo")}
        self.assertEqual(rows["Shingles:Landmark"]["how"], "Same name")
        self.assertEqual(rows["Underlayment Felt"]["suggestion"], self.i_felt)
        self.assertEqual(rows["Underlayment Felt"]["how"], "Looks the same")
        self.assertEqual(qbd_orders.accept_same_names(self.owner), 1)
        self.assertEqual(PriceBookItem.objects.get(name="Shingles:Landmark").qbd_item, self.i_shingle)
        self.assertNotIn("Shingles:Landmark", {r["item"].name for r in qbd_orders.materials("todo")})
        self.assertIn("Shingles:Landmark", {r["item"].name for r in qbd_orders.materials("all")})

    def test_recently_ordered_materials_come_first(self):
        a = PriceBookItem.objects.create(name="Alpha thing", category="accessory")
        b = PriceBookItem.objects.create(name="Zulu thing", category="accessory")
        self.order(lines=[(b, 1, 0, "")])
        names = [r["item"].name for r in qbd_orders.materials("todo")]
        self.assertLess(names.index("Zulu thing"), names.index("Alpha thing"))

    def test_picking_an_item_by_hand_and_the_rules_around_it(self):
        pb = PriceBookItem.objects.create(name="Ice and water", category="underlayment")
        rec(20, "item", "Underlayment:Ice & Water", "NonInventory")
        rec(21, "item", "Underlayment:Ice & Water Big", "NonInventory")
        with self.assertRaises(ValidationError):
            qbd_orders.pick_item(self.owner, pb.pk, "ice")                  # two fit
        with self.assertRaises(ValidationError):
            qbd_orders.pick_item(self.owner, pb.pk, "x")                    # too short
        with self.assertRaises(ValidationError):
            qbd_orders.pick_item(self.owner, pb.pk, "nothing like this")
        _pb, r = qbd_orders.pick_item(self.owner, pb.pk, "Ice & Water Big")
        self.assertEqual(PriceBookItem.objects.get(pk=pb.pk).qbd_item, r)
        with self.assertRaises(PermissionDenied):
            qbd_orders.pick_item(self.office, pb.pk, "Ice & Water Big")
        with self.assertRaises(ValidationError):
            qbd_orders.set_item(self.owner, pb.pk, self.vendor.pk)          # a vendor is not an item
        qbd_orders.set_item(self.owner, pb.pk, "")                          # clearing is allowed
        self.assertIsNone(PriceBookItem.objects.get(pk=pb.pk).qbd_item)

    def test_inactive_and_wrong_type_items_are_never_offered(self):
        pb = PriceBookItem.objects.create(name="Mystery", category="other")
        rec(30, "item", "Mystery", "Group")                                 # a type that cannot go on a purchase order
        rec(31, "item", "Mystery old", "NonInventory", active=False)
        with self.assertRaises(ValidationError):
            qbd_orders.pick_item(self.owner, pb.pk, "Mystery")

    def test_typed_in_lines_on_unsent_orders_are_listed_for_the_price_book(self):
        self.order(lines=[(None, 1, 0, "Special flashing"), (None, 2, 0, "Special flashing"), (self.pb_felt, 1, 0, "")])
        self.assertEqual(qbd_orders.typed_lines(), [("Special flashing", 2)])


class Pages(Base):
    def test_the_owner_sends_ticked_orders_and_a_viewer_cannot(self):
        o = self.order()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_orders"))
        self.assertContains(r, "4521")
        self.assertContains(r, "unpriced")
        self.order(lines=[(self.pb_shingle, 3, 3250, "")], po="4522")
        self.assertContains(self.client.get(reverse("qbd_orders")), "$97.50")                 # cents shown as dollars
        r = self.client.post(reverse("qbd_orders"), {"order": [o.pk], "since": str(timezone.localdate() - timedelta(days=14))}, follow=True)
        self.assertContains(r, "1 purchase order queued")
        self.assertEqual(QbdOrderPush.objects.get(order=o).outcome, "waiting")
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("qbd_orders"), {"order": [o.pk]}).status_code, 403)

    def test_nothing_is_ticked_for_you_and_unticked_means_nothing_sent(self):
        self.order()
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_orders"))
        self.assertNotContains(r, "checked")
        self.assertFalse(QbdOrderPush.objects.exists())

    def test_the_page_says_why_an_order_is_not_ready(self):
        loose = PriceBookItem.objects.create(name="Drip edge", category="flashing")
        self.order(lines=[(loose, 5, 0, "")])
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_orders"))
        self.assertContains(r, "is not matched to a QuickBooks item")
        self.assertContains(r, reverse("qbd_items"))

    def test_reset_needs_the_tick_box(self):
        o = self.order()
        push = qbd_orders.send(o, self.owner)
        push.outcome = "unknown"; push.save()
        self.client.force_login(self.owner)
        self.client.post(reverse("qbd_orders"), {"action": "reset", "push": push.pk})
        self.assertTrue(QbdOrderPush.objects.filter(pk=push.pk).exists())
        self.client.post(reverse("qbd_orders"), {"action": "reset", "push": push.pk, "looked": "1"})
        self.assertFalse(QbdOrderPush.objects.filter(pk=push.pk).exists())

    def test_the_materials_page_matches_by_suggestion_by_hand_and_in_bulk(self):
        PriceBookItem.objects.create(name="Shingles:Landmark", category="shingle")
        pb = PriceBookItem.objects.create(name="Starter strip", category="accessory")
        rec(40, "item", "Accessories:Starter Strip Pack", "NonInventory")
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_items"))
        self.assertContains(r, "Starter strip")
        self.assertContains(r, "Match the 1 with exactly the same name")
        self.client.post(reverse("qbd_items"), {"action": "same"}, follow=True)
        self.client.post(reverse("qbd_items"), {"action": "pick", "id": pb.pk, "q": "Starter Strip Pack"}, follow=True)
        self.assertEqual(PriceBookItem.objects.get(pk=pb.pk).qbd_item.full_name, "Accessories:Starter Strip Pack")
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("qbd_items"), {"action": "same"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("qbd_items")).status_code, 403)               # an ordinary office login does not see the QuickBooks pages at all

    def test_the_match_page_can_match_a_supplier_by_hand(self):
        loose = Supplier.objects.create(name="Weird Name Roofing")
        rec(50, "vendor", "WNR Supply")
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_match"))
        self.assertContains(r, "Weird Name Roofing")
        self.client.post(reverse("qbd_match"), {"action": "pick", "kind": "supplier", "id": loose.pk, "q": "WNR"}, follow=True)
        self.assertTrue(QbdMatch.objects.filter(supplier=loose, confirmed=True).exists())

    def test_the_catch_all_item_can_be_chosen_on_the_settings_page(self):
        from .. import qbd_settings
        self.assertIn("po_item", qbd_settings.FIELD_NAMES)
        self.assertNotIn("Item for typed-in purchase order lines", qbd_settings.missing())      # optional, like the deposit item
        qbd_settings.save(self.owner, {"po_item": str(self.i_other.pk)})
        self.assertEqual(qbd.link().po_item, self.i_other)


class ImportDoesNotDuplicate(Base):
    def test_a_quickbooks_purchase_order_with_the_number_of_one_we_made_is_not_imported_again(self):
        o = self.order(po="4521")
        plan = [{"status": "ready", "job": self.job1.pk, "number": "4521", "vendor": "Ridge Supply", "date": "2026-11-12", "how": "number", "lines": [{"text": "Shingles", "qty": "30", "unit": 0}]}]
        made = qbo_import.apply_purchases(plan)
        self.assertEqual(made.get("duplicates"), 1)
        self.assertEqual(MaterialOrder.objects.filter(job=self.job1).count(), 1)
        plan[0]["number"] = "9999"
        self.assertEqual(qbo_import.apply_purchases(plan).get("orders"), 1)                 # a different number is a real new order


# ============================================================================================================================================
# Prep for the next stages (r316): keep QuickBooks' answer, line ids, automatic sending when placed (off by default), subcontractor groundwork
# ============================================================================================================================================
import logging
from unittest import mock

from django.db import transaction

from .. import material_lists
from ..models import Subcontractor

REPLY = ("<PurchaseOrderRet><TxnID>PO-ABC</TxnID><EditSequence>77</EditSequence><RefNumber>4521</RefNumber>"
         "<PurchaseOrderLineRet><TxnLineID>LINE-1</TxnLineID><ItemRef><ListID>L3-1</ListID></ItemRef><Desc>Landmark shingles</Desc><Quantity>30</Quantity>"
         "<Rate>41.00</Rate><Amount>1230.00</Amount><CustomerRef><ListID>L2-1</ListID></CustomerRef></PurchaseOrderLineRet>"
         "<PurchaseOrderLineRet><TxnLineID>LINE-2</TxnLineID><ItemRef><ListID>L4-1</ListID></ItemRef><Desc>Felt</Desc><Quantity>2</Quantity></PurchaseOrderLineRet></PurchaseOrderRet>")


class KeptAnswers(Base):
    def run_one(self, order, reply):
        qbd_orders.send(order, self.owner)
        t = self.login()[0]
        self.send(t, HCP)
        self.reply(t, reply)

    def test_the_answer_to_a_change_is_kept_whether_it_worked_or_not(self):
        o = self.order()
        self.run_one(o, rs("PurchaseOrderAdd", REPLY))
        job = QbdJob.objects.get(kind="po_add")
        self.assertIn("<TxnID>PO-ABC</TxnID>", job.response)
        self.assertIn("<PurchaseOrderAddRq", job.body)                         # the request was always kept
        o2 = self.order(po="4522")
        self.run_one(o2, rs("PurchaseOrderAdd", "", code="3140", msg="Reference to Vendor is invalid"))
        refused = QbdJob.objects.filter(kind="po_add").order_by("-id").first()
        self.assertIn("3140", refused.response)
        self.assertIn("Reference to Vendor is invalid", refused.response)

    def test_the_answer_is_capped(self):
        o = self.order()
        self.run_one(o, rs("PurchaseOrderAdd", "<PurchaseOrderRet><TxnID>X</TxnID></PurchaseOrderRet>" + "<!--" + "x" * 30000 + "-->"))
        self.assertLessEqual(len(QbdJob.objects.get(kind="po_add").response), 20000)

    def test_each_lines_quickbooks_id_and_what_it_made_of_it_are_saved(self):
        o = self.order()
        self.run_one(o, rs("PurchaseOrderAdd", REPLY))
        push = QbdOrderPush.objects.get(order=o)
        lines = push.line_info()
        self.assertEqual([ln["id"] for ln in lines], ["LINE-1", "LINE-2"])
        self.assertEqual((lines[0]["item"], lines[0]["qty"], lines[0]["rate"], lines[0]["amount"], lines[0]["customer"]), ("L3-1", "30", "41.00", "1230.00", "L2-1"))
        self.assertEqual(lines[1]["rate"], "")                                  # an unpriced line: QuickBooks gave no rate

    def test_a_reply_without_line_details_is_still_a_success_with_no_lines(self):
        o = self.order()
        self.run_one(o, rs("PurchaseOrderAdd", "<PurchaseOrderRet><TxnID>PO-1</TxnID><EditSequence>1</EditSequence><RefNumber>4521</RefNumber></PurchaseOrderRet>"))
        push = QbdOrderPush.objects.get(order=o)
        self.assertEqual((push.outcome, push.line_info()), ("posted", []))
        push.line_ids = "not json"
        self.assertEqual(push.line_info(), [])                                  # a damaged value is ignored, not a crash

    def test_the_owner_can_read_the_request_and_answer_on_the_page(self):
        o = self.order()
        self.run_one(o, rs("PurchaseOrderAdd", REPLY))
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_orders"))
        self.assertContains(r, "Show request and answer")
        self.assertContains(r, "LINE-1")
        self.assertContains(r, "&lt;PurchaseOrderAddRq")                        # shown as text, escaped


class AutoSend(Base):
    def draft(self, **kw):
        return self.order(status="draft", **kw)

    def place(self, order):
        with self.captureOnCommitCallbacks(execute=True):
            material_lists.set_status(order, "placed", self.owner)

    def turn_on(self):
        qbd_orders.set_auto_send(self.owner, True)

    def test_it_is_off_by_default_and_placing_an_order_sends_nothing(self):
        self.assertFalse(qbd.link().auto_send_orders)
        self.place(self.draft())
        self.assertFalse(QbdOrderPush.objects.exists())

    def test_when_on_placing_an_order_queues_it(self):
        self.turn_on()
        o = self.draft()
        self.place(o)
        push = QbdOrderPush.objects.get(order=o)
        self.assertEqual(push.outcome, "waiting")
        self.assertIsNone(push.requested_by)                                    # nobody pressed a button
        self.assertIn("<PurchaseOrderAddRq", QbdJob.objects.get(pk=push.job_id).body)

    def test_it_waits_for_lines_saved_after_the_order_like_the_admin_does(self):
        self.turn_on()
        o = self.order(lines=[], status="draft")
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                o.status = "placed"; o.save()                                   # the parent is saved first...
                MaterialOrderLine.objects.create(order=o, price_book_item=self.pb_felt, quantity=2)     # ...its lines a moment later
        body = QbdJob.objects.get(kind="po_add").body
        self.assertIn("<ListID>L4-1</ListID>", body)

    def test_nothing_happens_when_changes_to_quickbooks_are_not_allowed(self):
        self.turn_on()
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        self.place(self.draft())
        self.assertFalse(QbdOrderPush.objects.exists())

    def test_an_order_that_is_not_ready_just_waits_and_placing_it_still_works(self):
        self.turn_on()
        QbdMatch.objects.filter(supplier=self.supplier).delete()
        o = self.draft()
        self.place(o)
        o.refresh_from_db()
        self.assertEqual(o.status, "placed")
        self.assertFalse(QbdOrderPush.objects.exists())
        self.assertIn("not matched to a QuickBooks vendor", qbd_orders.blocked(o))

    def test_moving_along_after_placed_does_not_send_again(self):
        self.turn_on()
        o = self.draft()
        self.place(o)
        QbdOrderPush.objects.all().delete()
        QbdJob.objects.all().delete()
        for status in ("confirmed", "delivered", "placed"):
            with self.captureOnCommitCallbacks(execute=True):
                material_lists.set_status(o, status, self.owner)
        self.assertFalse(QbdOrderPush.objects.exists())

    def test_going_back_to_draft_and_placing_again_is_a_new_placing(self):
        self.turn_on()
        o = self.draft()
        self.place(o)
        QbdOrderPush.objects.all().delete()
        material_lists.set_status(o, "draft", self.owner)
        self.place(o)
        self.assertTrue(QbdOrderPush.objects.filter(order=o).exists())

    def test_only_orders_placed_today_are_sent_automatically(self):
        self.turn_on()
        o = self.draft()
        o.placed_at = timezone.now() - timedelta(days=30); o.save()
        self.place(o)
        self.assertFalse(QbdOrderPush.objects.exists())

    def test_a_crash_while_queueing_never_stops_the_order_being_placed(self):
        self.turn_on()
        o = self.draft()
        with self.assertLogs("core.qbd_orders", level="WARNING"), mock.patch.object(qbd_orders, "send", side_effect=RuntimeError("boom")):
            self.place(o)
        o.refresh_from_db()
        self.assertEqual(o.status, "placed")

    def test_an_order_from_quickbooks_is_never_sent_back(self):
        self.turn_on()
        with self.captureOnCommitCallbacks(execute=True):
            o = MaterialOrder.objects.create(job=self.job1, supplier=self.supplier, status="placed", source_ref="9001", placed_at=timezone.now())
            MaterialOrderLine.objects.create(order=o, price_book_item=self.pb_felt, quantity=1)
        self.assertFalse(QbdOrderPush.objects.exists())

    def test_only_an_owner_can_turn_it_on_and_the_page_does_it(self):
        with self.assertRaises(PermissionDenied):
            qbd_orders.set_auto_send(self.office, True)
        self.client.force_login(self.owner)
        self.client.post(reverse("qbd_orders"), {"action": "auto", "auto": "1"}, follow=True)
        self.assertTrue(qbd.link().auto_send_orders)
        self.assertContains(self.client.get(reverse("qbd_orders")), "checked")
        self.client.post(reverse("qbd_orders"), {"action": "auto"}, follow=True)
        self.assertFalse(qbd.link().auto_send_orders)
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("qbd_orders"), {"action": "auto", "auto": "1"}).status_code, 403)


class SubcontractorGroundwork(Base):
    def test_a_subcontractor_can_be_matched_to_a_vendor_by_hand(self):
        sub = Subcontractor.objects.create(company="Gonzalez Crew LLC")
        rec(60, "vendor", "Gonzalez Roofing Crew")
        target, r = qbd_match.pick("subcontractor", sub.pk, "Gonzalez", self.owner)
        self.assertEqual(r.full_name, "Gonzalez Roofing Crew")
        m = QbdMatch.objects.get(subcontractor=sub)
        self.assertEqual((m.how, m.confirmed), ("manual", True))
        with self.assertRaises(PermissionDenied):
            qbd_match.pick("subcontractor", sub.pk, "Gonzalez", self.office)

    def test_the_match_page_offers_the_box_for_subcontractors_too(self):
        sub = Subcontractor.objects.create(company="Gonzalez Crew LLC")
        rec(60, "vendor", "Gonzalez Roofing Crew")
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("qbd_match")), 'value="subcontractor"')
        self.client.post(reverse("qbd_match"), {"action": "pick", "kind": "subcontractor", "id": sub.pk, "q": "Gonzalez"}, follow=True)
        self.assertTrue(QbdMatch.objects.filter(subcontractor=sub, confirmed=True).exists())

    def test_the_labor_item_is_an_optional_choice_on_the_settings_page(self):
        from .. import qbd_settings
        self.assertIn("po_sub_item", qbd_settings.FIELD_NAMES)
        self.assertNotIn("Item for subcontractor labor on purchase orders", qbd_settings.missing())
        qbd_settings.save(self.owner, {"po_sub_item": str(self.i_other.pk)})
        self.assertEqual(qbd.link().po_sub_item, self.i_other)


class UnitColumn(Base):
    """The unit can go in QuickBooks' U/M column instead of the end of the description (switch, off by default)."""

    def with_units(self, sets=True):
        lk = qbd.link(); lk.send_units = True; lk.save()
        if sets:                                                               # QuickBooks only takes a unit that is in the item's unit set
            us = rec(80, "unitset", "Roofing"); us.units = "Each|ea\nBundle|bnd\nRoll|roll"; us.save()
            QbdRecord.objects.filter(kind="item").update(unit_set="Roofing")
        return qbd.link()

    def order_with_units(self):
        o = self.order(lines=[(self.pb_shingle, 30, 0, "Landmark"), (self.pb_felt, 2, 0, "Felt")])
        for ln, unit in zip(o.lines.order_by("pk"), ("bnd", "roll")):
            ln.unit = unit; ln.save()
        return o

    def test_off_by_default_the_unit_stays_at_the_end_of_the_description(self):
        body = qbd_orders.body_for(self.order_with_units(), 1, qbd.link())
        self.assertIn("<Desc>Landmark (bnd)</Desc>", body)
        self.assertNotIn("<UnitOfMeasure>", body)

    def test_when_on_the_unit_goes_in_the_um_column_and_leaves_the_description(self):
        body = qbd_orders.body_for(self.order_with_units(), 1, self.with_units())
        self.assertIn("<Desc>Landmark</Desc><Quantity>30</Quantity><UnitOfMeasure>Bundle</UnitOfMeasure><CustomerRef>", body)      # the abbreviation we typed, as QuickBooks names the unit
        self.assertIn("<Desc>Felt</Desc><Quantity>2</Quantity><UnitOfMeasure>Roll</UnitOfMeasure>", body)
        self.assertNotIn("(bnd)", body)

    def test_the_um_comes_between_quantity_and_rate_as_quickbooks_requires(self):
        o = self.order(lines=[(self.pb_shingle, 3, 3250, "Landmark")])
        ln = o.lines.get(); ln.unit = "bundle"; ln.save()
        body = qbd_orders.body_for(o, 1, self.with_units())
        order = [body.index(t) for t in ("<ItemRef>", "<Desc>", "<Quantity>", "<UnitOfMeasure>", "<Rate>", "<Amount>", "<CustomerRef>")]
        self.assertEqual(order, sorted(order))

    def test_a_line_with_no_unit_sends_no_element_and_a_unit_the_set_lacks_stays_in_the_description(self):
        o = self.order(lines=[(self.pb_shingle, 3, 0, "Landmark"), (self.pb_felt, 1, 0, "Felt")])
        ln = o.lines.order_by("pk")[1]; ln.unit = "<b> & co"; ln.save()
        body = qbd_orders.body_for(o, 1, self.with_units())
        self.assertEqual(body.count("<UnitOfMeasure>"), 0)
        self.assertIn("<Desc>Felt (&lt;b&gt; &amp; co)</Desc>", body)           # not asked of QuickBooks, so it cannot be refused; escaped like any text

    def test_an_item_with_no_unit_set_never_gets_a_unit_element(self):          # the live failure: QuickBooks error 3210 for an item whose U/M set is blank
        o = self.order_with_units()
        body = qbd_orders.body_for(o, 1, self.with_units(sets=False))
        self.assertNotIn("<UnitOfMeasure>", body)
        self.assertIn("<Desc>Landmark (bnd)</Desc>", body)

    def test_one_item_without_a_set_does_not_stop_the_others(self):
        o = self.order_with_units()
        lk = self.with_units()
        QbdRecord.objects.filter(pk=self.i_felt.pk).update(unit_set="")
        body = qbd_orders.body_for(o, 1, lk)
        self.assertIn("<UnitOfMeasure>Bundle</UnitOfMeasure>", body)
        self.assertIn("<Desc>Felt (roll)</Desc>", body)

    def test_our_own_spelling_can_be_mapped_to_a_quickbooks_unit(self):
        from .. import qbd_units
        o = self.order(lines=[(self.pb_shingle, 3, 0, "Landmark")])
        ln = o.lines.get(); ln.unit = "Pkg"; ln.save()
        lk = self.with_units()
        self.assertNotIn("<UnitOfMeasure>", qbd_orders.body_for(o, 1, lk))
        qbd_units.set_map(self.owner, "pkg.", "Bundle")                          # loose: case, dots and a plural s do not matter
        self.assertIn("<UnitOfMeasure>Bundle</UnitOfMeasure>", qbd_orders.body_for(o, 1, lk))
        qbd_units.set_map(self.owner, "Pkg", "")
        self.assertNotIn("<UnitOfMeasure>", qbd_orders.body_for(o, 1, lk))

    def test_a_mapping_must_name_a_real_unit_and_only_an_owner_can_make_one(self):
        from .. import qbd_units
        self.with_units()
        with self.assertRaises(ValidationError):
            qbd_units.set_map(self.owner, "pkg", "Gigaparsec")
        with self.assertRaises(PermissionDenied):
            qbd_units.set_map(self.office, "pkg", "Bundle")

    def test_units_match_by_name_or_abbreviation_in_any_case_and_plural(self):
        from .. import qbd_units
        self.with_units()
        ctx = qbd_units.Context()
        self.i_shingle.refresh_from_db()
        self.assertEqual([ctx.unit_for(self.i_shingle, t) for t in ("EA", "each", "Bundles", "BND.", "rolls", "sq")], ["Each", "Each", "Bundle", "Bundle", "Roll", ""])

    def test_reading_the_unit_sets_and_each_items_set_from_quickbooks(self):
        sets = qbd.parse_xml("<R><UnitOfMeasureSetRet><ListID>US-1</ListID><Name>Roofing</Name><IsActive>true</IsActive><BaseUnit><Name>Each</Name><Abbreviation>ea</Abbreviation></BaseUnit>"
                             "<RelatedUnit><Name>Bundle</Name><Abbreviation>bnd</Abbreviation><ConversionRatio>3</ConversionRatio></RelatedUnit></UnitOfMeasureSetRet></R>")
        self.assertEqual(qbd._store("unitsets", list(sets)), 1)
        us = QbdRecord.objects.get(kind="unitset", list_id="US-1")
        self.assertEqual((us.name, us.units), ("Roofing", "Each|ea\nBundle|bnd"))
        items = qbd.parse_xml("<R><ItemNonInventoryRet><ListID>L3-1</ListID><EditSequence>9</EditSequence><Name>Landmark</Name><FullName>Shingles:Landmark</FullName>"
                              "<UnitOfMeasureSetRef><ListID>US-1</ListID><FullName>Roofing</FullName></UnitOfMeasureSetRef></ItemNonInventoryRet></R>")
        qbd._store("items", list(items))
        self.assertEqual(QbdRecord.objects.get(pk=self.i_shingle.pk).unit_set, "Roofing")

    def test_the_unit_set_is_part_of_the_read_only_check(self):
        jobs = qbd.enqueue_reads(self.owner)
        kinds = [j.kind for j in jobs]
        self.assertIn("unitsets", kinds)
        self.assertLess(kinds.index("unitsets"), kinds.index("items"))
        body = next(j.body for j in jobs if j.kind == "unitsets")
        self.assertIn("<UnitOfMeasureSetQueryRq", body)
        self.assertNotIn("iterator", body)

    def test_the_material_items_page_shows_the_set_and_saves_a_mapping(self):
        o = self.order(lines=[(self.pb_shingle, 3, 0, "Landmark")])
        ln = o.lines.get(); ln.unit = "pkg"; ln.save()
        self.with_units()
        self.client.force_login(self.owner)
        html = self.client.get(reverse("qbd_items"), {"show": "all"}).content.decode()
        self.assertIn("units: Roofing", html)
        self.assertIn('id="qi-units"', html)
        self.client.post(reverse("qbd_items"), {"action": "unitmap", "unit": "pkg", "qb_unit": "Bundle"}, follow=True)
        from ..models import QbdUnitMap
        self.assertEqual(QbdUnitMap.objects.get().qb_unit, "Bundle")
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("qbd_items"), {"action": "unitmap", "unit": "pkg", "qb_unit": ""}).status_code, 403)

    def test_only_an_owner_can_switch_it_and_the_page_does_it(self):
        with self.assertRaises(PermissionDenied):
            qbd_orders.set_send_units(self.office, True)
        self.client.force_login(self.owner)
        self.client.post(reverse("qbd_orders"), {"action": "units", "units": "1"}, follow=True)
        self.assertTrue(qbd.link().send_units)
        self.assertContains(self.client.get(reverse("qbd_orders")), "qo-units")
        self.client.post(reverse("qbd_orders"), {"action": "units"}, follow=True)
        self.assertFalse(qbd.link().send_units)
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("qbd_orders"), {"action": "units", "units": "1"}).status_code, 403)

    def test_a_real_send_uses_the_switch_and_a_refused_unit_can_be_sent_again_without_it(self):
        self.with_units()
        o = self.order_with_units()
        qbd_orders.send(o, self.owner)
        self.assertIn("<UnitOfMeasure>Bundle</UnitOfMeasure>", QbdJob.objects.get(kind="po_add").body)
        t = self.login()[0]
        self.send(t, HCP)
        self.reply(t, rs("PurchaseOrderAdd", "", code="3250", msg="The unit of measure is not valid for this item"))
        self.assertEqual(QbdOrderPush.objects.get(order=o).outcome, "refused")
        qbd_orders.set_send_units(self.owner, False)
        qbd_orders.send(o, self.owner)                                          # known not made: allowed again, now with the unit in the description
        self.assertIn("(bnd)", QbdJob.objects.filter(kind="po_add").order_by("-id").first().body)

    def test_the_priced_total_shows_in_dollars_on_the_page(self):
        o = self.order(lines=[(self.pb_shingle, 3, 3250, "")], po="4522")
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("qbd_orders")), "$97.50")


class ItemTypes(Base):
    """The QuickBooks item type (Non-inventory part, Inventory part ...) shown next to item names, so a wrong-type pick is easy to spot."""

    def test_labels_are_words_and_unknown_types_are_spaced_out(self):
        from ..qbd_settings import type_label
        self.assertEqual([type_label(t) for t in ("NonInventory", "Inventory", "Service", "OtherCharge")], ["Non-inventory part", "Inventory part", "Service", "Other charge"])
        self.assertEqual(type_label("InventoryAssembly"), "Inventory assembly")
        self.assertEqual(type_label(""), "")

    def test_the_materials_page_shows_the_type_of_the_matched_item_and_of_the_suggestion(self):
        rec(70, "item", "Underlayment:Synthetic", "Inventory")
        PriceBookItem.objects.create(name="Underlayment:Synthetic")                    # same name as an inventory part: it is suggested, and its type shows
        self.client.force_login(self.owner)
        r = self.client.get(reverse("qbd_items"), {"show": "all"})
        html = r.content.decode()
        self.assertRegex(html, r"Shingles:Landmark</b>\s*<span class=\"muted\">&middot; Non-inventory part</span>")        # the matched item
        self.assertRegex(html, r"Underlayment:Synthetic</b>\s*<span class=\"muted\">&middot; Inventory part</span>")       # the suggestion

    def test_the_more_than_one_fits_message_names_each_type(self):
        pb = PriceBookItem.objects.create(name="Ice and water", category="underlayment")
        rec(71, "item", "Underlayment:Ice A", "NonInventory")
        rec(72, "item", "Underlayment:Ice B", "Inventory")
        with self.assertRaises(ValidationError) as ctx:
            qbd_orders.pick_item(self.owner, pb.pk, "ice")
        message = " ".join(ctx.exception.messages)
        self.assertIn("Underlayment:Ice A (Non-inventory part)", message)
        self.assertIn("Underlayment:Ice B (Inventory part)", message)

    def test_the_change_note_for_a_match_includes_the_type(self):
        from ..models import ChangeLog
        pb = PriceBookItem.objects.create(name="Thing")
        qbd_orders.set_item(self.owner, pb.pk, self.i_felt.pk)
        notes = [c.changes[0]["new"] for c in ChangeLog.objects.filter(model="qbdlink")]
        self.assertTrue(any("Underlayment:Felt (Non-inventory part)" in n for n in notes))

    def test_the_catch_all_item_is_shown_with_its_type(self):
        lk = qbd.link(); lk.po_item = self.i_other; lk.save()
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("qbd_items")), "Other Materials</b> <span class=\"muted\">(Non-inventory part)</span>")

    def test_the_request_and_answer_detail_shows_item_names_and_types_not_raw_ids(self):
        o = self.order()
        qbd_orders.send(o, self.owner)
        t = self.login()[0]
        self.send(t, HCP)
        self.reply(t, rs("PurchaseOrderAdd", REPLY))
        self.client.force_login(self.owner)
        html = self.client.get(reverse("qbd_orders")).content.decode()
        self.assertRegex(html, r"Shingles:Landmark\s*<span class=\"muted\">&middot; Non-inventory part</span>")
        self.assertRegex(html, r"Underlayment:Felt\s*<span class=\"muted\">&middot; Non-inventory part</span>")

    def test_an_item_id_we_do_not_know_falls_back_to_the_raw_id(self):
        o = self.order()
        qbd_orders.send(o, self.owner)
        t = self.login()[0]
        self.send(t, HCP)
        self.reply(t, rs("PurchaseOrderAdd", REPLY.replace("<ListID>L3-1</ListID></ItemRef><Desc>Landmark", "<ListID>NOPE-1</ListID></ItemRef><Desc>Landmark")))
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("qbd_orders")), "<td>NOPE-1</td>")


class ItemUnitSets(Base):
    """Giving a QuickBooks item a unit set from Material items (blank -> a set only), as a normal queued change."""

    def setUp(self):
        super().setUp()
        self.uset = rec(90, "unitset", "Roofing"); self.uset.units = "Each|ea\nBundle|bnd"; self.uset.save()
        QbdRecord.objects.filter(kind="item").update(edit_sequence="5")
        for r in (self.i_shingle, self.i_felt, self.i_other):
            r.refresh_from_db()

    def test_the_change_is_one_mod_request_with_the_edit_sequence(self):
        from .. import qbd_units
        job = qbd_units.queue_item_set(self.owner, self.i_shingle.pk, self.uset.pk)
        self.assertEqual(job.kind, "item_unitset")
        self.assertEqual(job.body, f'<ItemNonInventoryModRq requestID="{job.pk}"><ItemNonInventoryMod><ListID>L3-1</ListID><EditSequence>5</EditSequence>'
                                   f"<UnitOfMeasureSetRef><ListID>L90-1</ListID></UnitOfMeasureSetRef></ItemNonInventoryMod></ItemNonInventoryModRq>")

    def test_it_never_replaces_a_set_an_item_already_has(self):
        from .. import qbd_units
        QbdRecord.objects.filter(pk=self.i_shingle.pk).update(unit_set="Other set")
        with self.assertRaises(ValidationError):
            qbd_units.queue_item_set(self.owner, self.i_shingle.pk, self.uset.pk)
        self.assertFalse(QbdJob.objects.filter(kind="item_unitset").exists())

    def test_it_needs_an_owner_and_changes_to_quickbooks_switched_on(self):
        from .. import qbd_units
        with self.assertRaises(PermissionDenied):
            qbd_units.queue_item_set(self.office, self.i_shingle.pk, self.uset.pk)
        qbd.save_settings(self.owner, username="topside", enabled=True, read_only=True, writes_allowed=False, company_file="", refresh_hours=0)
        with self.assertRaises(ValidationError):
            qbd_units.queue_item_set(self.owner, self.i_shingle.pk, self.uset.pk)

    def test_the_same_item_is_not_queued_twice_and_a_type_without_sets_is_refused(self):
        from .. import qbd_units
        qbd_units.queue_item_set(self.owner, self.i_shingle.pk, self.uset.pk)
        with self.assertRaises(ValidationError):
            qbd_units.queue_item_set(self.owner, self.i_shingle.pk, self.uset.pk)
        charge = rec(91, "item", "Fees:Dump", "OtherCharge"); charge.edit_sequence = "1"; charge.save()
        with self.assertRaises(ValidationError):
            qbd_units.queue_item_set(self.owner, charge.pk, self.uset.pk)

    def test_set_all_changes_only_matched_items_without_a_set_and_checks_the_count(self):
        from .. import qbd_units
        self.assertEqual({r.pk for r in qbd_units.unset_items()}, {self.i_felt.pk, self.i_shingle.pk})      # the catch-all item is not matched to a price book material
        with self.assertRaises(ValidationError):
            qbd_units.queue_all(self.owner, self.uset.pk, 5)
        self.assertEqual(qbd_units.queue_all(self.owner, self.uset.pk, 2), 2)
        self.assertEqual(QbdJob.objects.filter(kind="item_unitset").count(), 2)
        self.assertEqual(qbd_units.unset_items(), [])                          # waiting ones are not offered again

    def test_a_full_trip_stores_the_new_set_and_edit_sequence(self):
        from .. import qbd_units
        qbd_units.queue_item_set(self.owner, self.i_shingle.pk, self.uset.pk)
        t = self.login()[0]
        self.send(t, HCP)
        reply = ("<ItemNonInventoryRet><ListID>L3-1</ListID><EditSequence>6</EditSequence><Name>Landmark</Name><FullName>Shingles:Landmark</FullName>"
                 "<UnitOfMeasureSetRef><ListID>L90-1</ListID><FullName>Roofing</FullName></UnitOfMeasureSetRef></ItemNonInventoryRet>")
        self.reply(t, rs("ItemNonInventoryMod", reply))
        r = QbdRecord.objects.get(pk=self.i_shingle.pk)
        self.assertEqual((r.unit_set, r.edit_sequence), ("Roofing", "6"))
        self.assertEqual(QbdJob.objects.get(kind="item_unitset").status, "done")

    def test_a_refusal_is_shown_on_the_page(self):
        from .. import qbd_units
        qbd_units.queue_item_set(self.owner, self.i_shingle.pk, self.uset.pk)
        t = self.login()[0]
        self.send(t, HCP)
        self.reply(t, rs("ItemNonInventoryMod", "", code="3200", msg="The edit sequence is out of date"))
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("qbd_items")), "out of date")

    def test_the_page_offers_the_dropdowns_and_the_set_all_button_to_an_owner_only(self):
        self.client.force_login(self.owner)
        html = self.client.get(reverse("qbd_items"), {"show": "all"}).content.decode()
        self.assertIn('id="qi-setall"', html)
        self.assertIn('name="action" value="itemset"', html)
        self.client.post(reverse("qbd_items"), {"action": "itemsetall", "set": self.uset.pk, "expect": "2"}, follow=True)
        self.assertEqual(QbdJob.objects.filter(kind="item_unitset").count(), 2)
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("qbd_items"), {"action": "itemset", "item": self.i_felt.pk, "set": self.uset.pk}).status_code, 403)
