"""Tests: the job naming convention ("Re-roof 2026.10.02")."""
# ruff: noqa
import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import job_names
from core.models import Contact, Job, Property, StageDefinition


class JobNameTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.stage = StageDefinition.objects.create(key="lead", label="Lead", sort_order=1, applies_to="both")
        cls.c = Contact.objects.create(name="Dana Okafor")
        cls.site = Property.objects.create(contact=cls.c, address="12 Elm St", city="Conway")

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@x.com", "pw"))

    def mk(self, **kw):
        return Job.objects.create(site=self.site, primary_contact=self.c, stage=self.stage, **kw)

    def test_suggestions_by_type(self):
        d = datetime.date(2026, 10, 2)
        self.assertEqual(job_names.suggest("retail", d), "Re-roof 2026.10.02")
        self.assertEqual(job_names.suggest("insurance", d), "Re-roof 2026.10.02")
        self.assertEqual(job_names.suggest("repair", d), "Repair 2026.10.02")
        self.assertEqual(job_names.suggest("commercial", d), "Commercial 2026.10.02")

    def test_new_job_gets_a_name_and_a_typed_one_is_kept(self):
        auto = self.mk(job_type="repair")
        self.assertEqual(auto.name, f"Repair {timezone.localdate():%Y.%m.%d}")
        mine = self.mk(name="Garage Roof 2025.02.14")
        self.assertEqual(mine.name, "Garage Roof 2025.02.14")

    def test_existing_blank_job_is_not_renamed(self):
        j = self.mk()
        Job.objects.filter(pk=j.pk).update(name="")
        j.refresh_from_db()
        j.contract_total_cents = 5
        j.save()
        j.refresh_from_db()
        self.assertEqual(j.name, "")

    def test_search_by_name_and_by_customer(self):
        a = self.mk(name="Re-roof 2026.10.02")
        b = self.mk(name="Repair 2025.02.14")
        url = reverse("admin:autocomplete")
        def found(term):
            r = self.client.get(url, {"term": term, "app_label": "core", "model_name": "scheduleentry", "field_name": "job"})
            return {int(x["id"]) for x in r.json()["results"]}
        self.assertEqual(found("2025.02.14"), {b.pk})
        self.assertEqual(found("re-roof"), {a.pk})
        self.assertEqual(found("okafor repair"), {b.pk})

    def test_picker_label_shows_customer_and_name(self):
        a = self.mk(name="Re-roof 2026.10.02")
        r = self.client.get(reverse("admin:autocomplete"), {"term": "elm", "app_label": "core", "model_name": "scheduleentry", "field_name": "job"})
        text = r.json()["results"][0]["text"]
        self.assertIn("Dana Okafor", text)
        self.assertIn("Re-roof 2026.10.02", text)
        self.assertIn("12 Elm St", text)

    def test_add_form_prefilled_and_list_shows_name(self):
        r = self.client.get(reverse("admin:core_job_add"))
        self.assertContains(r, f"Re-roof {timezone.localdate():%Y.%m.%d}")
        self.assertContains(r, "core/job_name.js")
        self.mk(name="Repair 2025.02.14")
        r = self.client.get(reverse("admin:core_job_changelist"), {"all": "1", "q": "2025.02.14"})
        self.assertContains(r, "Repair 2025.02.14")

    def test_quickbooks_uses_the_job_name(self):
        from core import qbo_invoices
        j = self.mk(name="Re-roof 2026.10.02")
        self.assertEqual(qbo_invoices.job_name(j, "Roofing"), "Re-roof 2026.10.02")
        Job.objects.filter(pk=j.pk).update(name="")
        j.refresh_from_db()
        self.assertRegex(qbo_invoices.job_name(j, "Roofing"), r"^Roofing \d{4}\.\d{2}\.\d{2}$")

    def test_customers_page_finds_job_by_name(self):
        self.mk(name="Repair 2025.02.14")
        r = self.client.get(reverse("customer_directory"), {"q": "2025.02.14"})
        self.assertContains(r, "Dana Okafor")
        self.assertContains(r, "Repair 2025.02.14")


class PickerOrderTests(TestCase):
    """A customer or address you just added is the first thing in the job form's pickers (they used to have no order)."""

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@x.com", "pw"))

    def ids(self, field, model="job"):
        r = self.client.get(reverse("admin:autocomplete"), {"term": "", "app_label": "core", "model_name": model, "field_name": field})
        return [int(x["id"]) for x in r.json()["results"]]

    def test_newest_contact_and_property_first(self):
        made = [Contact.objects.create(name=f"Person {n}") for n in range(30)]
        self.assertEqual(self.ids("primary_contact")[0], made[-1].pk)
        props = [Property.objects.create(contact=made[0], address=f"{n} Test St") for n in range(30)]
        self.assertEqual(self.ids("site")[0], props[-1].pk)
