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


from .. import po_numbers
from ..models import BrandSettings, MaterialOrder, Supplier


class OrderTests(MaterialBase):
    def setUp(self):
        super().setUp()
        self.sup = Supplier.objects.create(name="ABC Supply", account_number="A1")
        self.lst = self.make_list()
        self.lst.shingle_color = "Silverwood"
        self.lst.delivery_note = "Driveway"
        self.lst.save()

    def test_po_numbers_use_the_counter_then_carry_on(self):
        self.assertEqual(po_numbers.claim(), "1")                       # nothing set, nothing used
        po_numbers.set_next("13670")
        self.assertEqual(po_numbers.claim(), "13670")
        self.assertEqual(po_numbers.claim(), "13671")
        MaterialOrder.objects.create(job=self.job1, supplier=self.sup, po_number="13672")
        self.assertEqual(po_numbers.claim(), "13673")                   # a used number is skipped
        po_numbers.set_next("")
        self.assertEqual(BrandSettings.objects.get(pk=1).next_po_number, None)

    def test_order_copies_lines_with_colors_and_marks_them(self):
        ids = [i.pk for i in self.lst.items.all()][:1]
        order = ml.create_order(self.job1, self.sup, ids)
        self.assertEqual(order.lines.get().description, "Shingles, Silverwood")
        self.assertEqual(order.delivery_note, "Driveway")
        self.assertEqual(self.lst.items.filter(order=order).count(), 1)
        with self.assertRaises(ml.MaterialListError):
            ml.create_order(self.job1, self.sup, ids)                   # already ordered
        self.assertEqual(len(ml.unordered(self.lst)), 1)

    def test_pages_make_print_and_move_an_order(self):
        po_numbers.set_next("13670")
        self.client.force_login(self.office_user)
        ids = [str(i.pk) for i in self.lst.items.all()]
        self.assertContains(self.client.get(reverse("order_new", args=[self.job1.pk])), "Pipe boots")
        r = self.client.post(reverse("order_new", args=[self.job1.pk]), {"supplier": self.sup.pk, "item": ids, "delivery_date": "2026-09-25", "delivery_window": "7-10am"})
        self.assertEqual(r.status_code, 302)
        order = MaterialOrder.objects.get()
        self.assertEqual(order.po_number, "13670")
        page = self.client.get(reverse("material_page", args=[self.job1.pk]))
        self.assertContains(page, "PO 13670")
        self.assertContains(page, "On PO 13670")
        printed = self.client.get(reverse("order_print", args=[order.pk]))
        for text in ("13670", "ABC Supply", "Pipe boots", "Silverwood", "7-10am"):
            self.assertContains(printed, text)
        self.client.post(reverse("order_status", args=[order.pk]), {"status": "placed"})
        order.refresh_from_db()
        self.assertEqual(order.status, "placed")
        self.assertIsNotNone(order.placed_at)

    def test_crew_cannot_order_or_see_orders(self):
        order = ml.create_order(self.job1, self.sup, [i.pk for i in self.lst.items.all()])
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("order_new", args=[self.job1.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("order_print", args=[order.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("order_status", args=[order.pk]), {"status": "placed"}).status_code, 403)
        self.assertNotContains(self.client.get(reverse("material_page", args=[self.job1.pk])), "Purchase orders")

    def test_setup_page_saves_the_po_number(self):
        from django.contrib.auth import get_user_model
        su = get_user_model().objects.create_superuser("boss_po", password="pw")
        self.client.force_login(su)
        self.client.post(reverse("job_numbers"), {"next_po": "13,670"})
        self.assertEqual(BrandSettings.objects.get(pk=1).next_po_number, 13670)
        self.client.post(reverse("job_numbers"), {"next_po": "abc"})
        self.assertEqual(BrandSettings.objects.get(pk=1).next_po_number, 13670)
        self.assertContains(self.client.get(reverse("job_numbers")), "13670")


class WarehouseRoleTests(MaterialBase):
    def setUp(self):
        super().setUp()
        from django.contrib.auth import get_user_model
        from ..models import Employee
        self.wh = get_user_model().objects.create_user("wh_mgr", password="pw")
        Employee.objects.create(name="Wanda Warehouse", role="warehouse", user=self.wh)
        roles.ensure_groups()
        roles.sync_user(self.wh, "warehouse")
        self.sup = Supplier.objects.create(name="ABC Supply")
        self.lst = self.make_list()

    def test_warehouse_checks_off_orders_and_prints_but_cannot_edit_money_or_jobs(self):
        self.client.force_login(self.wh)
        item = self.lst.items.first()
        r = self.client.post(reverse("material_tick"), json.dumps({"item": item.pk, "checked": True}), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        r = self.client.post(reverse("order_new", args=[self.job1.pk]), {"supplier": self.sup.pk, "item": [str(i.pk) for i in self.lst.items.all()]})
        self.assertEqual(r.status_code, 302)
        order = MaterialOrder.objects.get()
        self.assertEqual(self.client.get(reverse("order_print", args=[order.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("material_page", args=[self.job1.pk])).status_code, 200)
        u = self.wh
        for perm in ("core.change_job", "core.view_invoice", "core.view_estimate", "core.add_payment", "core.view_timeentry"):
            self.assertFalse(u.has_perm(perm), perm)
        self.assertTrue(u.has_perm("core.view_job"))
        self.assertTrue(u.has_perm("core.change_materiallistitem"))

    def test_role_exists_in_the_employee_choices(self):
        from ..models import Employee
        self.assertIn("warehouse", dict(Employee.Role.choices))
        self.assertIn("Role - Warehouse", roles.MANAGED)


class SubPoTests(MaterialBase):
    def setUp(self):
        super().setUp()
        from ..models import Subcontractor, SubWorkOrder
        self.sub = Subcontractor.objects.create(company="DC Roofing and Repairs", contact_name="Dee", phone="501-555-0100")
        self.wo = SubWorkOrder.objects.create(job=self.job1, subcontractor=self.sub, scope="Tear off and install", agreed_squares=Decimal("51"),
                                              rate_per_square_cents=10000, po_breakdown="Tear off 51 squares\nInstall 3 turbines ($60)",
                                              po_schedule="Monday 10/19", po_notes="Ice and water in valleys")
        b, _ = BrandSettings.objects.get_or_create(pk=1)
        b.sub_po_terms = "THIS AGREEMENT is a CONTRACT.\nThe Subcontractor must follow OSHA."
        b.save()

    def test_printing_claims_one_shared_number_and_shows_everything(self):
        po_numbers.set_next("13670")
        MaterialOrder.objects.create(job=self.job1, supplier=Supplier.objects.create(name="ABC"), po_number="13670")
        self.client.force_login(self.office)
        page = self.client.get(reverse("sub_po", args=[self.wo.pk]))
        self.assertEqual(page.status_code, 200)
        self.wo.refresh_from_db()
        self.assertEqual(self.wo.po_number, "13671")                 # 13670 was already a supplier order
        for text in ("13671", "DC Roofing and Repairs", "Tear off 51 squares", "Monday 10/19", "ICE AND WATER".title() if False else "Ice and water in valleys", "OSHA", "5,100.00"):
            self.assertContains(page, text)
        self.client.get(reverse("sub_po", args=[self.wo.pk]))
        self.wo.refresh_from_db()
        self.assertEqual(self.wo.po_number, "13671")                 # opening it again keeps the number

    def test_total_override_and_view_only_cannot_claim_a_number(self):
        self.wo.po_total_cents = 512700
        self.wo.save()
        self.client.force_login(self.office)
        self.assertContains(self.client.get(reverse("sub_po", args=[self.wo.pk])), "5,127.00")
        from ..models import SubWorkOrder
        other = SubWorkOrder.objects.create(job=self.job1, subcontractor=self.sub, scope="Gutters", agreed_squares=Decimal("1"), rate_per_square_cents=100)
        from django.contrib.auth import get_user_model
        from ..models import Employee
        d = get_user_model().objects.create_user("disp_po", password="pw")
        Employee.objects.create(name="Dee Dispatch", role="dispatcher", user=d)
        roles.sync_user(d, "dispatcher")
        self.client.force_login(d)
        self.assertEqual(self.client.get(reverse("sub_po", args=[other.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("sub_po", args=[self.wo.pk])).status_code, 200)

    def test_crew_cannot_open_it(self):
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("sub_po", args=[self.wo.pk])).status_code, 403)

    def test_admin_pages_show_the_print_link(self):
        self.client.force_login(self.office)
        page = self.client.get(reverse("admin:core_subworkorder_change", args=[self.wo.pk]))
        self.assertContains(page, "Make and print PO")
        self.assertContains(self.client.get(reverse("admin:core_subworkorder_changelist")), reverse("sub_po", args=[self.wo.pk]))
