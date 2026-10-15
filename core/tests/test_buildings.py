"""Tests: the building level under an address."""
# ruff: noqa
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.contrib.auth import get_user_model

from core import directory
from core.models import Building, Contact, Job, Property, StageDefinition


class BuildingTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.stage = StageDefinition.objects.create(key="lead", label="Lead", sort_order=1, applies_to="both")
        cls.c = Contact.objects.create(name="Oak Apartments LLC")
        cls.p = Property.objects.create(contact=cls.c, address="100 Oak St", city="Conway")
        cls.p2 = Property.objects.create(contact=cls.c, address="200 Elm St", city="Conway")
        cls.bc = Building.objects.create(property=cls.p, name="Building C")
        cls.bd = Building.objects.create(property=cls.p, name="Building D")

    def job(self, site=None, building=None):
        return Job.objects.create(site=site or self.p, primary_contact=self.c, stage=self.stage, building=building)


class ModelTests(BuildingTestBase):
    def test_names_are_unique_per_address_but_reusable_elsewhere(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Building.objects.create(property=self.p, name="Building C")
        Building.objects.create(property=self.p2, name="Building C")

    def test_building_must_belong_to_the_jobs_address(self):
        j = self.job(self.p2)
        j.building = self.bc
        with self.assertRaises(ValidationError):
            j.full_clean()

    def test_building_is_optional_and_removing_it_keeps_jobs(self):
        j = self.job(building=self.bc)
        self.bc.delete()
        j.refresh_from_db()
        self.assertIsNone(j.building)


class DirectoryTests(BuildingTestBase):
    def row(self, q=""):
        return directory.build_directory(q=q).customers[0]

    def test_without_buildings_the_list_stays_flat(self):
        self.job()
        self.assertEqual(self.row().groups, [])

    def test_groups_by_address_then_building_with_repeat_repairs_together(self):
        self.job(building=self.bc)
        self.job(building=self.bc)
        self.job(building=self.bd)
        self.job()                      # no building: sits under the address
        self.job(self.p2)
        g = {x.address: x for x in self.row().groups}
        self.assertEqual([n for n, _ in g["100 Oak St, Conway"].buildings], ["Building C", "Building D"])
        self.assertEqual(len(g["100 Oak St, Conway"].buildings[0][1]), 2)
        self.assertEqual(len(g["100 Oak St, Conway"].loose), 1)
        self.assertEqual(len(g["200 Elm St, Conway"].loose), 1)

    def test_search_finds_a_job_by_building_name(self):
        club = Building.objects.create(property=self.p, name="Clubhouse")
        j = self.job(building=club)
        self.job(building=self.bd)
        row = self.row("clubhouse")
        self.assertEqual([r.id for r in row.jobs if r.hit], [j.id])

    def test_directory_page_shows_building_headings(self):
        self.job(building=self.bc)
        u = get_user_model().objects.create_superuser("boss", "b@x.com", "pw")
        self.client.force_login(u)
        r = self.client.get(reverse("customer_directory"))
        self.assertContains(r, "Building C")
        self.assertContains(r, "100 Oak St")


class AdminTests(BuildingTestBase):
    def setUp(self):
        u = get_user_model().objects.create_superuser("boss", "b@x.com", "pw")
        self.client.force_login(u)

    def test_property_page_offers_buildings(self):
        r = self.client.get(reverse("admin:core_property_change", args=[self.p.pk]))
        self.assertContains(r, "Building C")

    def test_job_form_has_a_building_box(self):
        j = self.job(building=self.bc)
        r = self.client.get(reverse("admin:core_job_change", args=[j.pk]) + "?edit=1")
        self.assertContains(r, 'name="building"')

    def test_building_search_for_the_job_box_works(self):
        r = self.client.get(reverse("admin:autocomplete"), {"term": "Building C", "app_label": "core", "model_name": "job", "field_name": "building"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Building C", r.content.decode())
