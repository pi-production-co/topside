"""Tests: the job search used by every job picker and the Jobs list."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from core.models import Contact, Job, Property, StageDefinition


class JobSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.stage = StageDefinition.objects.create(key="lead", label="Lead", sort_order=1, applies_to="both")
        smith = Contact.objects.create(name="Pat Smith")
        jones = Contact.objects.create(name="Lee Jones")
        cls.oak = Property.objects.create(contact=smith, address="12 Oak Lane", city="Conway")
        cls.elm = Property.objects.create(contact=jones, address="9 Elm Street", city="Conway")
        cls.a = Job.objects.create(site=cls.oak, primary_contact=smith, stage=cls.stage, job_number="31000111-1", hcp_id="hcp_alpha")
        cls.b = Job.objects.create(site=cls.elm, primary_contact=jones, stage=cls.stage, job_number="31000222-1")
        cls.c = Job.objects.create(site=cls.elm, primary_contact=smith, stage=cls.stage, job_number="45000333")

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@x.com", "pw"))

    def found(self, term):
        r = self.client.get(reverse("admin:autocomplete"), {"term": term, "app_label": "core", "model_name": "scheduleentry", "field_name": "job"})
        self.assertEqual(r.status_code, 200)
        return {int(x["id"]) for x in r.json()["results"]}

    def test_finds_by_part_of_a_job_number(self):
        self.assertEqual(self.found("3100011"), {self.a.pk})
        self.assertEqual(self.found("31000"), {self.a.pk, self.b.pk})

    def test_finds_by_address_name_and_housecall_number_in_any_case(self):
        self.assertEqual(self.found("OAK lane"), {self.a.pk})
        self.assertEqual(self.found("jones"), {self.b.pk})
        self.assertEqual(self.found("ALPHA"), {self.a.pk})

    def test_every_word_must_match_somewhere(self):
        self.assertEqual(self.found("smith elm"), {self.c.pk})
        self.assertEqual(self.found("smith 45000"), {self.c.pk})
        self.assertEqual(self.found("smith nowhere"), set())

    def test_empty_search_lists_jobs(self):
        self.assertEqual(self.found(""), {self.a.pk, self.b.pk, self.c.pk})

    def test_jobs_list_search_uses_the_same_matching(self):
        r = self.client.get(reverse("admin:core_job_changelist"), {"q": "smith elm", "all": "1"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "45000333")
        self.assertNotContains(r, "31000111-1")
