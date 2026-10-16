"""Tests: job material lists (templates, estimate copy, colors, check-off, who can see and edit)."""
# ruff: noqa
import json
from decimal import Decimal

from django.contrib.auth.models import Group
from django.urls import reverse

from .. import material_lists as ml
from .. import roles
from ..models import (Estimate, EstimateLine, MaterialList, MaterialListItem, MaterialTemplate, MaterialTemplateItem,
                      PriceBookItem)
from .common import PhotoBase


class MaterialBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.shingle = PriceBookItem.objects.create(name="Architectural shingles", category="shingle", unit="sq", cost_cents=10000, price_cents=45000)
        self.labor = PriceBookItem.objects.create(name="Tear off", category="labor", unit="sq", cost_cents=1000, price_cents=5000)
        self.tpl = MaterialTemplate.objects.create(name="Standard re-roof")
        MaterialTemplateItem.objects.create(template=self.tpl, description="Shingles, {shingle}", quantity=Decimal("30"), unit="sq", sort_order=1)
        MaterialTemplateItem.objects.create(template=self.tpl, description="Pipe boots, {fixture}", quantity=Decimal("3"), unit="ea", sort_order=2)
        roles.ensure_groups()
        self.office_user = self.office
        roles.sync_user(self.office_user, "office")

    def make_list(self):
        return ml.add_from_template(self.job1, self.tpl)[0]


class RulesTests(MaterialBase):
    def test_template_copy_and_color_tokens(self):
        lst, n = ml.add_from_template(self.job1, self.tpl)
        self.assertEqual(n, 2)
        self.assertEqual(ml.rows(lst)[0]["text"], "Shingles, [shingle color]")
        lst.shingle_color, lst.fixture_color = "Silverwood", "Black"
        lst.save()
        self.assertEqual([r["text"] for r in ml.rows(lst)], ["Shingles, Silverwood", "Pipe boots, Black"])
        self.tpl.items.all().delete()                                   # editing the template never changes the job
        self.assertEqual(lst.items.count(), 2)

    def test_copy_from_estimate_takes_materials_only_and_skips_duplicates(self):
        est = Estimate.objects.create(job=self.job1, version=1, status="accepted")
        EstimateLine.objects.create(estimate=est, description="Architectural shingles", price_book_item=self.shingle, quantity=Decimal("25"), unit_price_cents=45000)
        EstimateLine.objects.create(estimate=est, description="Tear off", price_book_item=self.labor, quantity=Decimal("25"), unit_price_cents=5000)
        lst, added, _ = ml.add_from_estimate(self.job1)
        self.assertEqual(added, 1)
        self.assertEqual(lst.items.get().quantity, Decimal("25"))
        self.assertEqual(ml.add_from_estimate(self.job1)[1], 0)

    def test_check_records_who_and_progress(self):
        lst = self.make_list()
        item = lst.items.first()
        p = ml.check(item, True, self.office_user)
        item.refresh_from_db()
        self.assertEqual((p["checked"], p["total"]), (1, 2))
        self.assertEqual(item.checked_by, self.office_user)
        ml.check(item, False, self.office_user)
        item.refresh_from_db()
        self.assertFalse(item.checked)
        self.assertIsNone(item.checked_by)


class PageTests(MaterialBase):
    def tick(self, item, checked=True):
        return self.client.post(reverse("material_tick"), json.dumps({"item": item.pk, "checked": checked}), content_type="application/json")

    def test_office_edits_saves_and_checks_off(self):
        self.client.force_login(self.office_user)
        r = self.client.get(reverse("material_page", args=[self.job1.pk]))
        self.assertEqual(r.status_code, 200)
        r = self.client.post(reverse("material_from_template", args=[self.job1.pk]), {"template": self.tpl.pk})
        self.assertEqual(r.status_code, 302)
        lst = MaterialList.objects.get(job=self.job1)
        first, second = list(lst.items.all())
        self.client.post(reverse("material_save", args=[self.job1.pk]), {
            "shingle_color": "Silverwood", "delivery_note": "Driveway",
            f"desc_{first.pk}": "Shingles, {shingle}", f"qty_{first.pk}": "32", f"unit_{first.pk}": "sq", f"note_{first.pk}": "",
            f"desc_{second.pk}": "Pipe boots", f"qty_{second.pk}": "3", f"unit_{second.pk}": "ea", f"del_{second.pk}": "1",
            "new_desc": "Ridge vent", "new_qty": "4", "new_unit": "ea",
        })
        lst.refresh_from_db()
        self.assertEqual(lst.shingle_color, "Silverwood")
        self.assertEqual(sorted(lst.items.values_list("description", flat=True)), ["Ridge vent", "Shingles, {shingle}"])
        self.assertEqual(lst.items.get(description__startswith="Shingles").quantity, Decimal("32"))
        item = lst.items.first()
        r = self.tick(item)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["progress"]["checked"], 1)
        self.assertContains(self.client.get(reverse("material_print", args=[self.job1.pk])), "Silverwood")

    def test_bad_quantity_is_reported_not_saved(self):
        self.client.force_login(self.office_user)
        lst = self.make_list()
        it = lst.items.first()
        self.client.post(reverse("material_save", args=[self.job1.pk]), {f"desc_{it.pk}": "Shingles", f"qty_{it.pk}": "lots"})
        it.refresh_from_db()
        self.assertEqual(it.quantity, Decimal("30"))

    def test_crew_on_the_job_can_view_but_not_edit_or_check(self):
        lst = self.make_list()
        self.client.force_login(self.al_user)
        page = self.client.get(reverse("material_page", args=[self.job1.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Pipe boots")
        self.assertNotContains(page, 'name="new_desc"')
        self.assertEqual(self.tick(lst.items.first()).status_code, 403)
        self.assertEqual(self.client.post(reverse("material_save", args=[self.job1.pk]), {"shingle_color": "x"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("material_from_template", args=[self.job1.pk]), {"template": self.tpl.pk}).status_code, 403)
        lst.refresh_from_db()
        self.assertEqual(lst.shingle_color, "")

    def test_crew_not_on_the_job_is_refused(self):
        self.make_list()
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("material_page", args=[self.job1.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("material_print", args=[self.job1.pk])).status_code, 403)

    def test_overview_shows_the_materials_card(self):
        self.make_list()
        self.client.force_login(self.office_user)
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(r, "0 of 2 checked off")
