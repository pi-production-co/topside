"""Tests: the job form's Building box follows the chosen address (r299)."""
# ruff: noqa
import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from ..models import Building, Contact, Property


class BuildingBox(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@x.com", "pw"))
        c = Contact.objects.create(name="State University")
        self.a = Property.objects.create(contact=c, address="100 Campus Dr", city="Conway")
        self.b = Property.objects.create(contact=c, address="200 College Ave", city="Conway")
        Building.objects.create(property=self.a, name="Gym")
        Building.objects.create(property=self.a, name="Library")
        Building.objects.create(property=self.b, name="Gym")

    def ac(self, **extra):
        r = self.client.get("/app/autocomplete/", {"term": "", "app_label": "core", "model_name": "job", "field_name": "building", **extra})
        return [x["text"] for x in json.loads(r.content)["results"]]

    def test_only_the_chosen_addresses_buildings_are_offered(self):
        self.assertEqual(self.ac(property=self.a.pk), ["Gym (100 Campus Dr, Conway)", "Library (100 Campus Dr, Conway)"])
        self.assertEqual(self.ac(property=self.b.pk), ["Gym (200 College Ave, Conway)"])
        self.assertEqual(len(self.ac()), 3)                        # no address picked yet: all of them, each named with its address

    def test_two_buildings_share_one_address_and_a_name_is_reusable_at_another_address(self):
        r = self.client.post(reverse("admin:core_building_add") + "?_popup=1", {"property": self.a.pk, "name": "Science Hall", "notes": ""})
        self.assertEqual(Building.objects.filter(property=self.a).count(), 3)
        r = self.client.post(reverse("admin:core_building_add"), {"property": self.a.pk, "name": "Gym", "notes": ""})
        self.assertEqual(Building.objects.filter(property=self.a, name="Gym").count(), 1)       # the same name twice at one address is refused

    def test_add_form_arrives_with_the_address_filled_in(self):
        r = self.client.get(reverse("admin:core_building_add") + f"?_popup=1&property={self.a.pk}")
        self.assertContains(r, f'value="{self.a.pk}" selected')
