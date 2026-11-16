"""Tests: price book items made from the QuickBooks item list (core/pricebook_from_qb.py), and the item-type filter on the clean-up page."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from .. import pricebook_cleanup as pc
from .. import pricebook_from_qb as fq
from ..models import ChangeLog, Employee, PriceBookItem, QbdRecord
from .common import DashboardBase


def qb(i, full, detail="NonInventory", parent="", active=True):
    return QbdRecord.objects.create(kind="item", list_id=f"F{i}-1", full_name=full, name=full.split(":")[-1], parent_name=parent, detail=detail, active=active)


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        qb(1, "P.O. Items", detail="Group")
        self.land = qb(2, "P.O. Items:Landmark Shingles", parent="P.O. Items")
        self.felt = qb(3, "P.O. Items:Underlayment:Felt Roll", parent="P.O. Items:Underlayment")
        self.drip = qb(4, "P.O. Items:Drip Edge 10ft", parent="P.O. Items")
        self.misc = qb(5, "Misc Supplies")                                       # non-inventory, but not under the header
        qb(6, "Inventory Widget", detail="Inventory")
        qb(7, "Services:Roofing Labor", detail="Service", parent="Services")
        qb(8, "P.O. Items:Old Thing", parent="P.O. Items", active=False)         # inactive: never offered


class Reading(Base):
    def test_counts_by_type(self):
        counts = {key: n for key, _label, n in fq.type_counts()}
        self.assertEqual(counts, {"NonInventory": 4, "Inventory": 1, "Service": 1, "OtherCharge": 0})

    def test_records_by_type_and_header(self):
        self.assertEqual({r.full_name for r in fq.records("NonInventory")}, {self.land.full_name, self.felt.full_name, self.drip.full_name, "Misc Supplies"})
        self.assertEqual({r.name for r in fq.records("NonInventory", "p.o. items")}, {"Landmark Shingles", "Felt Roll", "Drip Edge 10ft"})

    def test_bad_requests_say_what_is_wrong(self):
        with self.assertRaises(fq.FromQbError):
            fq.records("Bogus")
        with self.assertRaisesMessage(fq.FromQbError, "no non-inventory part items"):
            fq.records("NonInventory", "Nowhere")
        with self.assertRaisesMessage(fq.FromQbError, "no other charge items"):
            fq.records("OtherCharge")
        QbdRecord.objects.all().delete()
        with self.assertRaisesMessage(fq.FromQbError, "has not sent its items yet"):
            fq.records("NonInventory")

    def test_the_category_is_guessed_from_the_whole_name_including_parents(self):
        self.assertEqual(fq.guess_category(self.land), "shingle")
        self.assertEqual(fq.guess_category(self.felt), "underlayment")
        self.assertEqual(fq.guess_category(self.drip), "flashing")
        self.assertEqual(fq.guess_category(self.misc), "other")


class Planning(Base):
    def test_each_item_is_new_to_match_already_matched_or_skipped(self):
        PriceBookItem.objects.create(name="landmark shingles")                                  # there already, not matched: just link it
        PriceBookItem.objects.create(name="Felt Roll", qbd_item=self.misc)                      # that name belongs to a different QuickBooks item: skip
        PriceBookItem.objects.create(name="Something", qbd_item=self.drip)                      # this QuickBooks item is already matched
        plan = fq.make_plan("NonInventory", "P.O. Items")
        status = {row["record"].full_name: row["status"] for row in plan["rows"]}
        self.assertEqual(status, {self.land.full_name: "link", self.felt.full_name: "skipped", self.drip.full_name: "done"})
        self.assertEqual((plan["new"], plan["link"], plan["done"], plan["skipped"]), (0, 1, 1, 1))

    def test_two_items_that_would_get_the_same_name_use_their_full_names(self):
        qb(20, "P.O. Items:Cap:Ridge Vent", parent="P.O. Items:Cap")
        qb(21, "P.O. Items:Soffit:Ridge Vent", parent="P.O. Items:Soffit")
        names = {row["name"] for row in fq.make_plan("NonInventory", "P.O. Items")["rows"] if "Ridge" in row["name"]}
        self.assertEqual(names, {"Cap:Ridge Vent", "Soffit:Ridge Vent"})


class Applying(Base):
    def test_it_creates_matched_items_and_is_safe_to_run_again(self):
        made = fq.apply(self.boss, "NonInventory", "P.O. Items")
        self.assertEqual(made, {"new": 3, "link": 0, "relink": 0})
        pb = PriceBookItem.objects.get(name="Landmark Shingles")
        self.assertEqual((pb.qbd_item_id, pb.category), (self.land.pk, "shingle"))
        self.assertEqual(PriceBookItem.objects.get(name="Felt Roll").category, "underlayment")
        again = fq.apply(self.boss, "NonInventory", "P.O. Items")
        self.assertEqual(again, {"new": 0, "link": 0, "relink": 0})
        self.assertEqual(PriceBookItem.objects.count(), 3)                                      # nothing duplicated

    def test_an_existing_item_is_only_matched_and_never_changed(self):
        PriceBookItem.objects.create(name="Landmark Shingles", category="decking", cost_cents=1234)
        made = fq.apply(self.boss, "NonInventory", "P.O. Items")
        self.assertEqual(made, {"new": 2, "link": 1, "relink": 0})
        pb = PriceBookItem.objects.get(name="Landmark Shingles")
        self.assertEqual((pb.qbd_item_id, pb.category, pb.cost_cents), (self.land.pk, "decking", 1234))

    def test_the_action_is_written_to_the_change_history(self):
        fq.apply(self.boss, "NonInventory", "P.O. Items")
        note = ChangeLog.objects.filter(model="pricebookitem").latest("pk").changes[0]["new"]
        self.assertIn("3 added", note)
        self.assertIn("non-inventory part", note)

    def test_permissions(self):
        change_only = self.limited_user("change_pricebookitem")
        with self.assertRaises(PermissionDenied):
            fq.apply(change_only, "NonInventory", "P.O. Items")                                 # adding needs the add permission too
        self.assertFalse(PriceBookItem.objects.exists())

    def test_an_executive_is_refused(self):
        user = get_user_model().objects.create_user("execy", password="pw", is_staff=True)
        Employee.objects.create(name="Exec Y", role="executive", user=user)
        with self.assertRaises(PermissionDenied):
            fq.apply(get_user_model().objects.get(pk=user.pk), "NonInventory", "P.O. Items")


class Page(Base):
    def test_the_preview_shows_what_would_happen_and_changes_nothing(self):
        r = self.client.get(reverse("pricebook_from_qb"), {"go": "1", "type": "NonInventory", "header": "P.O. Items"})
        self.assertContains(r, "Landmark Shingles")
        self.assertContains(r, "Add 3, match 0")
        self.assertFalse(PriceBookItem.objects.exists())

    def test_applying_needs_a_preview_that_is_still_true(self):
        url = reverse("pricebook_from_qb")
        self.client.post(url, {"type": "NonInventory", "header": "P.O. Items", "expect": "99"}, follow=True)
        self.assertFalse(PriceBookItem.objects.exists())
        r = self.client.post(url, {"type": "NonInventory", "header": "P.O. Items", "expect": "3"}, follow=True)
        self.assertContains(r, "Added 3 items")
        self.assertEqual(PriceBookItem.objects.count(), 3)
        r = self.client.post(url, {"type": "NonInventory", "header": "P.O. Items", "expect": "0"}, follow=True)
        self.assertContains(r, "Nothing to add")

    def test_only_people_who_may_add_and_change_the_price_book_can_use_it(self):
        self.limited_user("view_pricebookitem")
        self.assertEqual(self.client.get(reverse("pricebook_from_qb")).status_code, 403)

    def test_it_is_linked_from_the_import_page_and_the_materials_tabs(self):
        self.assertContains(self.client.get(reverse("pricebook_import")), reverse("pricebook_from_qb"))
        self.assertContains(self.client.get(reverse("qbd_items")), reverse("pricebook_from_qb"))
        from django.test import override_settings
        with override_settings(MENU_SLIM=True):
            self.assertContains(self.client.get(reverse("deliveries")), reverse("pricebook_from_qb"))


class CleanupByType(Base):
    def test_the_cleanup_can_keep_only_items_that_match_a_quickbooks_type(self):
        fq.apply(self.boss, "NonInventory", "")                                                 # every non-inventory part, any header
        PriceBookItem.objects.create(name="Inventory Widget")                                   # the item that came from an inventory report
        PriceBookItem.objects.create(name="Gift basket")
        items, kept = pc.not_under_header("", "NonInventory")
        self.assertEqual({pb.name for pb in items}, {"Inventory Widget", "Gift basket"})
        self.assertEqual(kept, 4)

    def test_type_and_header_together_and_neither_is_refused(self):
        PriceBookItem.objects.create(name="Misc Supplies")
        items, _ = pc.not_under_header("P.O. Items", "NonInventory")
        self.assertEqual([pb.name for pb in items], ["Misc Supplies"])                          # non-inventory, but not under the header
        with self.assertRaisesMessage(pc.CleanupError, "or choose an item type"):
            pc.not_under_header("", "")

    def test_the_page_offers_and_uses_the_type(self):
        PriceBookItem.objects.create(name="Gift basket")
        r = self.client.get(reverse("pricebook_cleanup"), {"scope": "header", "header": "", "type": "NonInventory"})
        self.assertContains(r, "Non-inventory part (4)")
        self.assertContains(r, "Gift basket")
        self.assertContains(r, 'name="type" value="NonInventory"')


class Rematch(Base):
    """A price book built from the inventory report has items matched to inventory parts; the same-named non-inventory part can take over, but only when asked."""

    def setUp(self):
        super().setUp()
        self.inv = qb(30, "Landmark Shingles", detail="Inventory")                              # the inventory part the old price book item is matched to
        self.old = PriceBookItem.objects.create(name="Landmark Shingles", qbd_item=self.inv)

    def test_without_the_option_such_an_item_is_skipped_and_left_alone(self):
        plan = fq.make_plan("NonInventory", "P.O. Items")
        status = {row["record"].full_name: row["status"] for row in plan["rows"]}
        self.assertEqual(status[self.land.full_name], "skipped")
        fq.apply(self.boss, "NonInventory", "P.O. Items")
        self.assertEqual(PriceBookItem.objects.get(pk=self.old.pk).qbd_item, self.inv)

    def test_with_the_option_it_moves_to_the_non_inventory_item_and_nothing_else_changes(self):
        self.old.category = "shingle"; self.old.cost_cents = 555; self.old.save()
        plan = fq.make_plan("NonInventory", "P.O. Items", rematch=True)
        self.assertEqual((plan["relink"], plan["new"]), (1, 2))
        made = fq.apply(self.boss, "NonInventory", "P.O. Items", rematch=True)
        self.assertEqual(made, {"new": 2, "link": 0, "relink": 1})
        pb = PriceBookItem.objects.get(pk=self.old.pk)
        self.assertEqual((pb.qbd_item, pb.category, pb.cost_cents), (self.land, "shingle", 555))
        self.assertEqual(PriceBookItem.objects.filter(name="Landmark Shingles").count(), 1)     # not duplicated

    def test_the_page_offers_the_option_and_applies_it(self):
        url = reverse("pricebook_from_qb")
        r = self.client.get(url, {"go": "1", "type": "NonInventory", "header": "P.O. Items"})
        self.assertContains(r, "tick the box above to move it")
        r = self.client.get(url, {"go": "1", "type": "NonInventory", "header": "P.O. Items", "rematch": "1"})
        self.assertContains(r, "Add 2, match 0 and move 1")
        r = self.client.post(url, {"type": "NonInventory", "header": "P.O. Items", "rematch": "1", "expect": "3"}, follow=True)
        self.assertContains(r, "moved 1 from another QuickBooks item")
        self.assertEqual(PriceBookItem.objects.get(pk=self.old.pk).qbd_item, self.land)
