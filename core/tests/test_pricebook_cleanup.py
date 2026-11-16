"""Tests: Price book clean-up (core/pricebook_cleanup.py): undo an import, keep only what is under a QuickBooks header; hide is reversible, delete only for unused items."""
# ruff: noqa
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from .. import pricebook_cleanup as pc
from ..models import ChangeLog, MaterialOrder, MaterialOrderLine, PriceBookItem, QbdRecord, Supplier
from .common import DashboardBase


def qb(i, full, kind="item", detail="NonInventory", parent=""):
    return QbdRecord.objects.create(kind=kind, list_id=f"Q{i}-1", full_name=full, name=full.split(":")[-1], parent_name=parent, detail=detail)


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        qb(1, "P.O. Items", detail="Group")                                  # the header itself
        self.q_land = qb(2, "P.O. Items:Landmark Shingles", parent="P.O. Items")
        self.q_felt = qb(3, "P.O. Items:Underlayment:Felt Roll", parent="P.O. Items:Underlayment")      # two levels down
        self.q_tim = qb(4, "P.O. Items:Timberline HDZ", parent="P.O. Items")
        qb(5, "Services:Roofing Labor", parent="Services")                  # a real item, but not under the header
        self.land = self.pb("Landmark Shingles")                            # same name
        self.felt = self.pb("felt roll")                                    # same name, other capitals, two levels down
        self.tim = self.pb("GAF Timberline HDZ")                            # a similar name
        self.labor = self.pb("Roofing Labor")                               # exists in QuickBooks, but not under the header
        self.gift = self.pb("Gift basket")
        self.mapped = self.pb("Totally different name")
        self.mapped.qbd_item = self.q_land; self.mapped.save()              # matched by hand to an item under the header: kept whatever it is called

    def pb(self, name, **kw):
        return PriceBookItem.objects.create(name=name, category="other", **kw)

    def use(self, item):
        job = self.job("estimate", name="Ann Lee", address="1 Main St")
        sup = Supplier.objects.get_or_create(name="Ridge Supply")[0]
        o = MaterialOrder.objects.create(job=job, supplier=sup, status="placed")
        return MaterialOrderLine.objects.create(order=o, price_book_item=item, quantity=1)


class Matching(Base):
    def test_items_under_the_header_are_kept_and_the_rest_are_candidates(self):
        items, kept = pc.not_under_header("P.O. Items")
        self.assertEqual({pb.name for pb in items}, {"Roofing Labor", "Gift basket"})
        self.assertEqual(kept, 4)                                           # landmark, felt, timberline (similar) and the hand-matched one

    def test_the_header_is_matched_without_regard_to_capitals_and_spaces(self):
        items, _ = pc.not_under_header("  p.o. items ")
        self.assertEqual({pb.name for pb in items}, {"Roofing Labor", "Gift basket"})

    def test_a_header_with_nothing_under_it_or_no_items_at_all_says_so(self):
        with self.assertRaisesMessage(pc.CleanupError, 'no items under "Nope"'):
            pc.not_under_header("Nope")
        with self.assertRaisesMessage(pc.CleanupError, "Type the QuickBooks header"):
            pc.not_under_header("")
        QbdRecord.objects.all().delete()
        with self.assertRaisesMessage(pc.CleanupError, "has not sent its items yet"):
            pc.not_under_header("P.O. Items")

    def test_inactive_quickbooks_items_do_not_count(self):
        self.q_land.active = False; self.q_land.save()
        items, _ = pc.not_under_header("P.O. Items")
        self.assertIn("Landmark Shingles", {pb.name for pb in items})

    def test_unknown_scope_is_refused(self):
        with self.assertRaises(pc.CleanupError):
            pc.scope_items("", "", "")


class Batches(Base):
    def stamp(self, items, when):
        for i, pb in enumerate(items):
            PriceBookItem.objects.filter(pk=pb.pk).update(created_at=when + timedelta(seconds=i * 20))

    def test_an_import_looks_like_items_created_close_together(self):
        PriceBookItem.objects.all().delete()
        now = timezone.now().replace(microsecond=0)
        first = [self.pb(f"Old {i}") for i in range(6)]
        second = [self.pb(f"New {i}") for i in range(7)]
        loose = [self.pb("Typed by hand 1"), self.pb("Typed by hand 2")]
        self.stamp(first, now - timedelta(days=3)); self.stamp(second, now - timedelta(hours=1))
        self.stamp(loose[:1], now - timedelta(days=2)); self.stamp(loose[1:], now - timedelta(days=1))
        found = pc.batches()
        self.assertEqual([b["count"] for b in found], [7, 6])               # newest first; two lone items are not an import
        self.assertEqual({pb.name for pb in pc.batch_items(found[0]["key"])}, {f"New {i}" for i in range(7)})
        self.assertEqual(len(pc.batch_items(found[1]["key"])), 6)

    def test_a_bad_or_empty_batch_is_refused(self):
        with self.assertRaises(pc.CleanupError):
            pc.batch_items("nonsense")
        with self.assertRaises(pc.CleanupError):
            pc.batch_items("2001-01-01T00:00:00+00:00|2001-01-02T00:00:00+00:00")


class Preview(Base):
    def test_counts_split_used_from_unused_and_hidden_from_visible(self):
        self.use(self.gift)
        self.labor.active = False; self.labor.save()
        p = pc.preview([self.labor, self.gift])
        self.assertEqual((p["total"], p["visible"], p["hidden"], p["in_use"], p["deletable"]), (2, 1, 1, 1, 1))
        self.assertEqual(p["in_use_sample"][0]["uses"], 1)


class Actions(Base):
    def test_hide_is_reversible_and_leaves_what_uses_the_item_alone(self):
        line = self.use(self.gift)
        n = pc.hide(self.boss, [self.gift.pk, self.labor.pk])
        self.assertEqual(n, 2)
        self.assertFalse(PriceBookItem.objects.get(pk=self.gift.pk).active)
        line.refresh_from_db()
        self.assertEqual(line.price_book_item_id, self.gift.pk)             # the order line still points at it
        self.assertEqual(pc.show(self.boss, [self.gift.pk, self.labor.pk]), 2)
        self.assertTrue(PriceBookItem.objects.get(pk=self.gift.pk).active)

    def test_delete_removes_only_unused_items_and_reports_the_rest(self):
        self.use(self.gift)
        deleted, skipped = pc.delete_unused(self.boss, [self.gift.pk, self.labor.pk])
        self.assertEqual((deleted, skipped), (1, 1))
        self.assertTrue(PriceBookItem.objects.filter(pk=self.gift.pk).exists())
        self.assertFalse(PriceBookItem.objects.filter(pk=self.labor.pk).exists())

    def test_every_action_is_written_to_the_change_history(self):
        pc.hide(self.boss, [self.gift.pk])
        pc.delete_unused(self.boss, [self.labor.pk])
        notes = [c.changes[0]["new"] for c in ChangeLog.objects.filter(model="pricebookitem")]
        self.assertTrue(any("hidden" in n for n in notes))
        self.assertTrue(any("deleted" in n and "Roofing Labor" in n for n in notes))

    def test_someone_who_may_change_but_not_delete_can_hide_only(self):
        change_only = self.limited_user("change_pricebookitem")
        self.assertEqual(pc.hide(change_only, [self.gift.pk]), 1)           # may hide
        with self.assertRaises(PermissionDenied):
            pc.delete_unused(change_only, [self.labor.pk])                  # may not delete

    def test_someone_who_may_only_view_can_do_nothing(self):
        nobody = self.limited_user("view_pricebookitem")
        with self.assertRaises(PermissionDenied):
            pc.hide(nobody, [self.labor.pk])

    def test_an_executive_is_refused(self):
        from .test_menu_sidebar import SlimSidebarBase
        from django.contrib.auth import get_user_model
        from ..models import Employee
        user = get_user_model().objects.create_user("execx", password="pw", is_staff=True)
        Employee.objects.create(name="Exec X", role="executive", user=user)
        with self.assertRaises(PermissionDenied):
            pc.hide(get_user_model().objects.get(pk=user.pk), [self.gift.pk])


class Page(Base):
    def scope(self, **extra):
        return {"scope": "header", "header": "P.O. Items", **extra}

    def test_the_page_opens_and_previews_a_header_scope(self):
        r = self.client.get(reverse("pricebook_cleanup"))
        self.assertContains(r, "Price book clean-up")
        r = self.client.get(reverse("pricebook_cleanup"), self.scope())
        self.assertContains(r, "Gift basket")
        self.assertContains(r, "Roofing Labor")
        self.assertNotContains(r, "Landmark Shingles</td>")                 # kept items are not offered
        self.assertContains(r, "4 price book items match")

    def test_hide_needs_the_preview_to_still_be_true_and_then_hides(self):
        url = reverse("pricebook_cleanup")
        self.client.post(url, self.scope(action="hide", expect="99"), follow=True)               # stale preview
        self.assertTrue(PriceBookItem.objects.get(pk=self.gift.pk).active)
        r = self.client.post(url, self.scope(action="hide", expect="2"), follow=True)
        self.assertContains(r, "Hid 2 items")
        self.assertFalse(PriceBookItem.objects.get(pk=self.gift.pk).active)
        self.assertTrue(PriceBookItem.objects.get(pk=self.land.pk).active)                       # a kept item is untouched

    def test_delete_needs_the_exact_typed_confirmation(self):
        url = reverse("pricebook_cleanup")
        self.client.post(url, self.scope(action="delete", expect="2", confirm="yes"), follow=True)
        self.assertTrue(PriceBookItem.objects.filter(pk=self.gift.pk).exists())
        r = self.client.post(url, self.scope(action="delete", expect="2", confirm="DELETE 2"), follow=True)
        self.assertContains(r, "Deleted 2 items")
        self.assertFalse(PriceBookItem.objects.filter(pk__in=[self.gift.pk, self.labor.pk]).exists())

    def test_delete_leaves_used_items_and_says_so(self):
        self.use(self.gift)
        url = reverse("pricebook_cleanup")
        r = self.client.post(url, self.scope(action="delete", expect="2", confirm="DELETE 1"), follow=True)
        self.assertContains(r, "Deleted 1 item")
        self.assertContains(r, "1 were left alone")
        self.assertTrue(PriceBookItem.objects.filter(pk=self.gift.pk).exists())

    def test_hidden_items_can_be_shown_again_from_the_page(self):
        pc.hide(self.boss, [self.gift.pk])
        url = reverse("pricebook_cleanup")
        r = self.client.get(url, {"scope": "hidden"})
        self.assertContains(r, "Gift basket")
        self.client.post(url, {"scope": "hidden", "action": "show", "expect": "1"}, follow=True)
        self.assertTrue(PriceBookItem.objects.get(pk=self.gift.pk).active)

    def test_an_office_login_without_delete_permission_does_not_see_the_delete_box(self):
        self.limited_user("change_pricebookitem")
        r = self.client.get(reverse("pricebook_cleanup"), self.scope())
        self.assertContains(r, "pc-hide")
        self.assertNotContains(r, "pc-delete-box")
        self.client.post(reverse("pricebook_cleanup"), self.scope(action="delete", expect="2", confirm="DELETE 2"))
        self.assertTrue(PriceBookItem.objects.filter(pk=self.gift.pk).exists())

    def test_people_who_may_not_change_the_price_book_get_403(self):
        self.limited_user("view_pricebookitem")
        self.assertEqual(self.client.get(reverse("pricebook_cleanup")).status_code, 403)

    def test_it_is_linked_from_the_import_page_the_items_page_and_the_materials_tabs(self):
        for name in ("pricebook_import", "qbd_items"):
            self.assertContains(self.client.get(reverse(name)), reverse("pricebook_cleanup"))
        from django.test import override_settings
        with override_settings(MENU_SLIM=True):
            self.assertContains(self.client.get(reverse("deliveries")), reverse("pricebook_cleanup"))
