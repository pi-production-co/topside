"""Tests: satellite backdrop for roof pins (core/roof_pins.py, core/roof_pin_views.py)."""
from decimal import Decimal
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from .. import roof_pins as rp
from ..models import RoofPin, RoofPlan
from .common import DashboardBase

KEY = override_settings(GOOGLE_MAPS_API_KEY="test-key")


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.j = self.job("estimate", name="Mall", address="9 Plaza")
        self.j.site.latitude, self.j.site.longitude = Decimal("34.770000"), Decimal("-92.270000")
        self.j.site.save()


class MathTests(Base):
    def test_shift_and_fraction_agree_with_the_page(self):
        lat, lng = rp.shift_view(34.77, -92.27, 20, 0.25, 0.25)
        self.assertEqual((lat, lng), (34.769824, -92.269785))      # same numbers the page's JavaScript gives
        x, y = rp.fraction_for(34.77, -92.27, 20, lat, lng)
        self.assertAlmostEqual(x, 0.75, places=3)
        self.assertAlmostEqual(y, 0.75, places=3)
        self.assertEqual(rp.fraction_for(34.77, -92.27, 20, 34.77, -92.27), (0.5, 0.5))

    def test_url_is_a_live_satellite_picture_with_the_key(self):
        with KEY:
            u = rp.satellite_url(34.77, -92.27, 20)
        self.assertIn("maptype=satellite", u)
        self.assertIn("zoom=20", u)
        self.assertIn("key=test-key", u)
        self.assertIn("size=640x640", u)


class PlanTests(Base):
    @KEY
    def test_create_keeps_no_picture(self):
        plan = rp.create_satellite_plan(self.j, self.boss, 34.77, -92.27, 20)
        self.assertEqual((plan.source, plan.zoom, plan.name), ("satellite", 20, "Satellite 1"))
        self.assertFalse(plan.image)
        d = rp.plan_dict(plan, self.boss)
        self.assertTrue(d["satellite"])
        self.assertIn("staticmap", d["image"])
        self.assertFalse(d["locked"])

    def test_needs_the_key_and_sane_numbers(self):
        with self.assertRaises(rp.PinError):
            rp.create_satellite_plan(self.j, self.boss, 34.77, -92.27, 20)           # no key set
        with KEY:
            for bad in [(95, -92, 20), (34, -200, 20), (34, -92, 12), (34, -92, 25), ("x", -92, 20), (34, -92, None)]:
                with self.assertRaises(rp.PinError):
                    rp.create_satellite_plan(self.j, self.boss, *bad)
        self.assertEqual(RoofPlan.objects.count(), 0)

    @KEY
    def test_pins_work_and_lock_the_framing(self):
        plan = rp.create_satellite_plan(self.j, self.boss, 34.77, -92.27, 20)
        rp.reframe(plan, 34.7701, -92.2701, 19)
        plan.refresh_from_db()
        self.assertEqual((plan.center_lat, plan.zoom), (34.7701, 19))
        pin = rp.add_pin(plan, self.boss, 0.4, 0.6)
        self.assertEqual(pin.number, 1)
        with self.assertRaises(rp.PinError):
            rp.reframe(plan, 34.7, -92.2, 19)
        self.assertTrue(rp.plan_dict(plan, self.boss)["locked"])

    @KEY
    def test_reframe_is_only_for_satellite_and_delete_works(self):
        up = RoofPlan.objects.create(job=self.j, name="Photo")
        with self.assertRaises(rp.PinError):
            rp.reframe(up, 34.77, -92.27, 20)
        plan = rp.create_satellite_plan(self.j, self.boss, 34.77, -92.27, 20, name="  North  roof ")
        self.assertEqual(plan.name, "North roof")
        rp.delete_plan(plan)
        self.assertFalse(RoofPlan.objects.filter(pk=plan.pk).exists())

    def test_job_centre_uses_saved_position_else_looks_it_up_once(self):
        self.assertEqual(rp.job_center(self.j), (34.77, -92.27))
        site = self.j.site
        site.latitude = site.longitude = None
        site.save()
        with mock.patch("core.geocoding.geocode_address", return_value=(Decimal("35.1"), Decimal("-92.4"))) as g:
            self.assertEqual(rp.job_center(self.j), (35.1, -92.4))
            self.assertEqual(rp.job_center(self.j), (35.1, -92.4))
            self.assertEqual(g.call_count, 1)
        site.latitude = site.longitude = None
        site.save()
        with mock.patch("core.geocoding.geocode_address", return_value=None):
            self.assertIsNone(rp.job_center(self.j))


class ViewTests(Base):
    @KEY
    def test_page_offers_satellite_only_when_the_key_is_set(self):
        r = self.client.get(reverse("roof_pins", args=[self.j.pk]))
        self.assertContains(r, 'id="rp-sat"')
        self.assertContains(r, "34.77")
        self.assertContains(r, 'id="rp-plan-form"')              # picture upload is still there
        r = self.client.get(reverse("roof_pins", args=[self.j.pk]))
        with override_settings(GOOGLE_MAPS_API_KEY=""):
            self.assertNotContains(self.client.get(reverse("roof_pins", args=[self.j.pk])), 'id="rp-sat"')

    @KEY
    def test_add_reframe_and_pin_over_the_wire(self):
        r = self.client.post(reverse("roof_plan_add", args=[self.j.pk]), {"source": "satellite", "lat": "34.77", "lng": "-92.27", "zoom": "20", "name": "Whole roof"})
        plan = RoofPlan.objects.get()
        self.assertIn(f"plan={plan.pk}", r["Location"])
        page = self.client.get(reverse("roof_pins", args=[self.j.pk]) + f"?plan={plan.pk}")
        self.assertContains(page, "maptype=satellite")
        self.assertContains(page, 'id="rp-here"')
        r = self.client.post(reverse("roof_plan_reframe", args=[plan.pk]), {"lat": "34.7701", "lng": "-92.2701", "zoom": "19"}).json()
        self.assertTrue(r["ok"])
        self.assertEqual(r["plan"]["zoom"], 19)
        self.assertTrue(self.client.post(reverse("roof_pin_add"), {"plan": plan.pk, "x": "0.5", "y": "0.5", "kind": "leak"}).json()["ok"])
        r = self.client.post(reverse("roof_plan_reframe", args=[plan.pk]), {"lat": "34.7", "lng": "-92.2", "zoom": "19"}).json()
        self.assertFalse(r["ok"])
        self.assertEqual(RoofPin.objects.count(), 1)

    @KEY
    def test_bad_input_and_no_permission(self):
        r = self.client.post(reverse("roof_plan_add", args=[self.j.pk]), {"source": "satellite", "lat": "", "lng": "", "zoom": "20"}, follow=True)
        self.assertContains(r, "Choose the spot on the map")
        self.assertEqual(list(RoofPlan.objects.values_list("name", flat=True)), ["Roof"])       # only the automatic first view; the bad form made nothing
        RoofPlan.objects.all().delete()
        plan = rp.create_satellite_plan(self.j, self.boss, 34.77, -92.27, 20)
        self.limited_user("view_job")
        self.assertEqual(self.client.post(reverse("roof_plan_reframe", args=[plan.pk]), {"lat": "34.7", "lng": "-92.2", "zoom": "19"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("roof_plan_add", args=[self.j.pk]), {"source": "satellite", "lat": "34", "lng": "-92", "zoom": "20"}).status_code, 403)


class AutoAndOverviewTests(Base):
    @KEY
    def test_first_visit_makes_the_view_by_itself_once(self):
        r = self.client.get(reverse("roof_pins", args=[self.j.pk]), follow=True)
        plan = RoofPlan.objects.get()
        self.assertEqual((plan.source, plan.zoom, plan.name), ("satellite", 19, "Roof"))
        self.assertContains(r, "Adjust the view")
        self.assertContains(r, "maptype=satellite")
        self.client.get(reverse("roof_pins", args=[self.j.pk]))
        self.assertEqual(RoofPlan.objects.count(), 1)

    @KEY
    def test_not_made_without_permission_position_or_key(self):
        self.limited_user("view_job", "view_jobfile")
        self.client.get(reverse("roof_pins", args=[self.j.pk]))
        self.assertEqual(RoofPlan.objects.count(), 0)
        self.client.force_login(self.boss)
        site = self.j.site
        site.latitude = site.longitude = None
        site.save()
        with mock.patch("core.geocoding.geocode_address", return_value=None):
            self.client.get(reverse("roof_pins", args=[self.j.pk]))
        self.assertEqual(RoofPlan.objects.count(), 0)
        with override_settings(GOOGLE_MAPS_API_KEY=""):
            self.assertIsNone(rp.ensure_first_view(self.j, self.boss))

    @KEY
    def test_overview_card_shows_before_and_after_a_view_exists(self):
        d = rp.overview(self.j, self.boss)                       # no view yet: shows the address from the saved position, saves nothing
        self.assertIn("staticmap", d["image"])
        self.assertFalse(d["has_plan"])
        self.assertEqual(RoofPlan.objects.count(), 0)
        page = self.client.get(reverse("job_overview", args=[self.j.pk]))
        self.assertContains(page, 'id="jo-roofview"')
        plan = rp.create_satellite_plan(self.j, self.boss, 34.77, -92.27, 19)
        rp.add_pin(plan, self.boss, 0.25, 0.75)
        done = rp.add_pin(plan, self.boss, 0.5, 0.5)
        rp.set_fixed(done, self.boss, True)
        d = rp.overview(self.j, self.boss)
        self.assertTrue(d["has_plan"])
        self.assertEqual((d["open"], d["pins"][0]["left"], d["pins"][0]["top"]), (1, 25.0, 75.0))
        self.assertIn("size=400x400", d["image"])
        page = self.client.get(reverse("job_overview", args=[self.j.pk]))
        self.assertContains(page, "1 open pin on the roof")
        self.assertContains(page, "left:25.00%")

    def test_overview_is_empty_without_key_or_permission(self):
        self.assertIsNone(rp.overview(self.j, self.boss))
        self.assertNotContains(self.client.get(reverse("job_overview", args=[self.j.pk])), 'id="jo-roofview"')
        with KEY:
            self.limited_user("view_job")
            self.assertIsNone(rp.overview(self.j, self.boss.__class__.objects.get(username="limited")))
