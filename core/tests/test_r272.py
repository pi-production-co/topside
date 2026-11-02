"""Tests: geofencing on the time clock (core/geofence.py)."""
# ruff: noqa
from decimal import Decimal

from django.urls import reverse

from .. import geofence
from ..models import BrandSettings, TimeEntry
from .common import MyDayBase

SITE = (34.7465, -92.2896)                        # Little Rock
NEAR = {"lat": 34.7467, "lng": -92.2897, "acc": 12}          # about 25 m away
FAR = {"lat": 34.8000, "lng": -92.2896, "acc": 10}           # about 6 km away


class Base(MyDayBase):
    def setUp(self):
        super().setUp()
        BrandSettings.objects.update_or_create(pk=1, defaults={"geofence_on": True, "geofence_feet": 500})
        site = self.job1.site
        site.latitude, site.longitude = Decimal(str(SITE[0])), Decimal(str(SITE[1]))
        site.save()
        self.client.force_login(self.al_user)

    def punch(self, action, geo=None, **kw):
        body = {"action": action, **kw}
        if geo is not None:
            body["geo"] = geo
        return self.post("myday_clock", body).json()

    def entry(self):
        return TimeEntry.objects.get(employee=self.al)


class PunchTests(Base):
    def test_near_punch_is_recorded_not_flagged(self):
        self.assertTrue(self.punch("in", NEAR, job=self.job1.pk)["ok"])
        e = self.entry()
        self.assertEqual(e.geo_flag, "")
        self.assertLess(e.in_distance_m, 100)
        self.assertAlmostEqual(e.in_lat, NEAR["lat"])
        self.punch("out", NEAR)
        e.refresh_from_db()
        self.assertIsNotNone(e.out_distance_m)

    def test_far_punch_is_allowed_and_flagged(self):
        r = self.punch("in", FAR, job=self.job1.pk)
        self.assertTrue(r["ok"])                                  # never blocked
        e = self.entry()
        self.assertEqual(e.geo_flag, "far")
        self.assertGreater(e.in_distance_m, 5000)

    def test_clock_out_far_flags_too_and_keeps_the_worst(self):
        self.punch("in", NEAR, job=self.job1.pk)
        self.punch("out", FAR)
        self.assertEqual(self.entry().geo_flag, "far")

    def test_refused_location_is_flagged_no_location(self):
        self.assertTrue(self.punch("in", {"err": "denied"}, job=self.job1.pk)["ok"])
        e = self.entry()
        self.assertEqual((e.geo_flag, e.in_lat), ("no_location", None))

    def test_missing_geo_on_a_job_is_no_location(self):
        self.punch("in", None, job=self.job1.pk)
        self.assertEqual(self.entry().geo_flag, "no_location")

    def test_bad_numbers_are_treated_as_no_location(self):
        self.punch("in", {"lat": "abc", "lng": 999}, job=self.job1.pk)
        self.assertEqual(self.entry().geo_flag, "no_location")

    def test_poor_accuracy_gets_limited_credit(self):
        wide = dict(FAR, acc=50000)
        self.punch("in", wide, job=self.job1.pk)
        self.assertEqual(self.entry().geo_flag, "far")

    def test_small_accuracy_slack_near_the_edge(self):
        # about 190 m (620 ft) away with 100 m accuracy: inside the 500 ft radius once the phone's own error is allowed for
        edge = {"lat": SITE[0] + 0.0017, "lng": SITE[1], "acc": 100}
        self.punch("in", edge, job=self.job1.pk)
        self.assertEqual(self.entry().geo_flag, "")

    def test_shop_punch_never_flagged(self):
        self.punch("in", FAR, activity="shop")
        self.assertEqual(self.entry().geo_flag, "")

    def test_site_without_a_map_point_is_not_flagged(self):
        s = self.job2.site
        self.assertIsNone(s.latitude)
        self.punch("in", FAR, job=self.job2.pk)
        self.assertEqual(self.entry().geo_flag, "")

    def test_off_by_default_stores_nothing(self):
        BrandSettings.objects.filter(pk=1).update(geofence_on=False)
        self.punch("in", FAR, job=self.job1.pk)
        e = self.entry()
        self.assertEqual((e.geo_flag, e.in_lat), ("", None))


class PageAndOfficeTests(Base):
    def test_pages_switch_the_location_check_on_and_say_so(self):
        r = self.client.get(reverse("myday"))
        self.assertContains(r, "var on = true")
        self.assertContains(r, "asked where it is, one time")
        BrandSettings.objects.filter(pk=1).update(geofence_on=False)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, "var on = false")
        self.assertNotContains(r, "asked where it is, one time")

    def test_office_list_shows_flag_and_review_action(self):
        self.punch("in", FAR, job=self.job1.pk)
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_timeentry_changelist"))
        self.assertContains(r, "Far from the job")
        e = self.entry()
        self.client.post(reverse("admin:core_timeentry_changelist"), {"action": "location_ok", "_selected_action": [e.pk]}, follow=True)
        e.refresh_from_db()
        self.assertIsNotNone(e.geo_reviewed_at)
        self.assertNotContains(self.client.get(reverse("admin:core_timeentry_changelist")), "Far from the job")

    def test_brand_page_has_the_switch(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("admin:core_brandsettings_change", args=[1])), "Check where crews clock in")

    def test_distance_math(self):
        self.assertAlmostEqual(geofence.haversine_m(0, 0, 0, 1), 111195, delta=200)
        self.assertEqual(geofence.miles(100), "328 ft")
        self.assertEqual(geofence.miles(3000), "1.9 mi")
