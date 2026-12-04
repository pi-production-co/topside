"""Tests (r400): street view on customer and job pages, facing the house; the view from above is one click away on the customer page."""
from decimal import Decimal
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from core import geocoding, streetview
from core.models import Property

from .common import EstimateBase

OK = {"status": "OK", "location": {"lat": 34.750100, "lng": -92.290000}}     # the street photo, just north of the house
HOUSE = (Decimal("34.750000"), Decimal("-92.290000"))


class Rules(EstimateBase):
    def setUp(self):
        super().setUp()
        streetview._paused_until = 0.0
        self.prop = self.job.site
        Property.objects.filter(pk=self.prop.pk).update(latitude=HOUSE[0], longitude=HOUSE[1])
        self.prop.refresh_from_db()

    def test_bearing(self):
        self.assertEqual(streetview.bearing(0, 0, 1, 0), 0)            # north
        self.assertEqual(streetview.bearing(0, 0, 0, 1), 90)           # east
        self.assertEqual(streetview.bearing(1, 0, 0, 0), 180)          # south

    @override_settings(GOOGLE_MAPS_API_KEY="test-key")
    def test_looked_up_once_and_faces_the_house(self):
        with mock.patch.object(geocoding, "_fetch_json", return_value=OK) as fetch:
            v = streetview.view_for(self.prop, streetview.Budget())
            streetview.view_for(self.prop, streetview.Budget())
        self.assertEqual(fetch.call_count, 1)                           # saved; not looked up again
        self.prop.refresh_from_db()
        self.assertEqual((self.prop.street_state, self.prop.street_heading), ("ok", 180))      # photo is north of the house: face south
        self.assertIn("embed/v1/streetview", v["embed_url"])
        self.assertIn("heading=180", v["embed_url"])
        self.assertIn("location=34.750100%2C-92.290000", v["embed_url"])

    @override_settings(GOOGLE_MAPS_API_KEY="test-key")
    def test_looked_up_again_when_the_position_moves(self):
        with mock.patch.object(geocoding, "_fetch_json", return_value=OK) as fetch:
            streetview.view_for(self.prop, streetview.Budget())
            self.prop.latitude = Decimal("34.760000")
            self.prop.save()
            streetview.view_for(self.prop, streetview.Budget())
        self.assertEqual(fetch.call_count, 2)

    @override_settings(GOOGLE_MAPS_API_KEY="test-key")
    def test_no_street_photos_and_failures(self):
        with mock.patch.object(geocoding, "_fetch_json", return_value={"status": "ZERO_RESULTS"}):
            v = streetview.view_for(self.prop, streetview.Budget())
        self.assertEqual((v["state"], v["embed_url"]), ("none", ""))
        p2 = Property.objects.create(contact=self.contact, address="2 Elm", latitude=HOUSE[0], longitude=HOUSE[1])
        with mock.patch.object(geocoding, "_fetch_json", side_effect=OSError("down")):
            v = streetview.view_for(p2, streetview.Budget())
        self.assertEqual(v["state"], "")
        self.assertIn("embed/v1/streetview", v["embed_url"])           # still shown, just facing north
        p2.refresh_from_db()
        self.assertEqual(p2.street_for, "")                             # tried again next time

    @override_settings(GOOGLE_MAPS_API_KEY="test-key")
    def test_a_page_looks_up_only_a_few(self):
        props = [Property.objects.create(contact=self.contact, address=f"{i} Oak", latitude=HOUSE[0], longitude=HOUSE[1]) for i in range(6)]
        budget = streetview.Budget()
        with mock.patch.object(geocoding, "_fetch_json", return_value=OK) as fetch:
            for p in props:
                streetview.view_for(p, budget)
        self.assertEqual(fetch.call_count, streetview.LOOKUPS_PER_PAGE)

    def test_without_a_key_it_is_a_link(self):
        v = streetview.view_for(self.prop, streetview.Budget())
        self.assertEqual(v["embed_url"], "")
        self.assertIn("map_action=pano", v["link"])


class Pages(EstimateBase):
    def setUp(self):
        super().setUp()
        streetview._paused_until = 0.0
        Property.objects.filter(pk=self.job.site.pk).update(latitude=HOUSE[0], longitude=HOUSE[1])

    def test_customer_page_street_first_with_from_above(self):
        r = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertContains(r, 'data-show="street" class="on"')
        self.assertContains(r, ">From above</button>")
        self.assertContains(r, "Open street view")
        self.assertContains(r, "Open satellite view")

    @override_settings(GOOGLE_MAPS_API_KEY="test-key")
    def test_customer_page_starts_from_above_where_there_are_no_street_photos(self):
        with mock.patch.object(geocoding, "_fetch_json", return_value={"status": "ZERO_RESULTS"}):
            r = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertContains(r, 'data-show="above" class="on"')
        self.assertContains(r, "Google has no street photos here.")

    @override_settings(GOOGLE_MAPS_API_KEY="test-key")
    def test_job_page_has_street_view_beside_the_roof(self):
        with mock.patch.object(geocoding, "_fetch_json", return_value=OK):
            r = self.client.get(reverse("job_overview", args=[self.job.pk]))
        self.assertContains(r, 'id="jo-street"')
        self.assertContains(r, "embed/v1/streetview")


class Refused(EstimateBase):
    def setUp(self):
        super().setUp()
        streetview._paused_until = 0.0              # another test in this process may have left a pause (e.g. a refused geocode lookup)

    def tearDown(self):
        streetview._paused_until = 0.0
        super().tearDown()

    @override_settings(GOOGLE_MAPS_API_KEY="test-key")
    def test_a_refusal_pauses_lookups(self):
        props = [Property.objects.create(contact=self.contact, address=f"{i} Pine", latitude=HOUSE[0], longitude=HOUSE[1]) for i in range(3)]
        with mock.patch.object(geocoding, "_fetch_json", return_value={"status": "REQUEST_DENIED"}) as fetch:
            for p in props:
                v = streetview.view_for(p, streetview.Budget())
        self.assertEqual(fetch.call_count, 1)
        self.assertIn("embed/v1/streetview", v["embed_url"])            # still shown, facing north
