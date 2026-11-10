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
        self.assertEqual(job_names.suggest("commercial", d), "Re-roof 2026.10.02")
        self.assertEqual(job_names.suggest("commercial", d, "construction"), "General Construction 2026.10.02")
        self.assertEqual(job_names.suggest("retail", d, "repair"), "Repair 2026.10.02")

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


class SiteFollowsCustomerTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@x.com", "pw"))
        self.a = Contact.objects.create(name="Ann Alpha")
        self.b = Contact.objects.create(name="Bo Beta")
        self.pa1 = Property.objects.create(contact=self.a, address="1 Alpha Way", city="Conway")
        self.pa2 = Property.objects.create(contact=self.a, address="2 Alpha Way", city="Conway")
        self.pb = Property.objects.create(contact=self.b, address="9 Beta Rd", city="Conway")

    def sites(self, **extra):
        r = self.client.get(reverse("admin:autocomplete"), {"term": "", "app_label": "core", "model_name": "job", "field_name": "site", **extra})
        self.assertEqual(r.status_code, 200)
        return r.json()["results"]

    def test_all_addresses_without_a_customer(self):
        self.assertEqual({int(x["id"]) for x in self.sites()}, {self.pa1.pk, self.pa2.pk, self.pb.pk})

    def test_only_the_chosen_customers_addresses(self):
        self.assertEqual({int(x["id"]) for x in self.sites(contact=self.a.pk)}, {self.pa1.pk, self.pa2.pk})
        self.assertEqual({int(x["id"]) for x in self.sites(contact=self.b.pk)}, {self.pb.pk})
        self.assertEqual(self.sites(contact="999999"), [])

    def test_a_junk_customer_value_is_ignored(self):
        self.assertEqual(len(self.sites(contact="abc")), 3)

    def test_address_label_names_the_customer(self):
        self.assertEqual([x["text"] for x in self.sites(contact=self.b.pk)], ["9 Beta Rd, Conway (Bo Beta)"])

    def test_form_loads_the_script_with_customer_before_site(self):
        r = self.client.get(reverse("admin:core_job_add"))
        self.assertContains(r, "core/job_site.js")
        html = r.content.decode()
        self.assertLess(html.index('id="id_primary_contact"'), html.index('id="id_site"'))

    def test_add_address_form_starts_with_the_customer(self):
        r = self.client.get(reverse("admin:core_property_add"), {"contact": self.a.pk, "_popup": 1})
        self.assertContains(r, f'<option value="{self.a.pk}" selected')


class FillBlankTests(JobNameTests):
    def blank(self, **kw):
        j = self.mk(**kw)
        Job.objects.filter(pk=j.pk).update(name="")
        return Job.objects.get(pk=j.pk)

    def test_blank_jobs_get_type_and_start_day_and_repeats_are_numbered(self):
        a = self.blank(job_type="repair", sold_at=datetime.date(2026, 11, 2))
        b = self.blank(job_type="repair", sold_at=datetime.date(2026, 11, 2))
        c = self.blank(job_type="retail", sold_at=datetime.date(2025, 3, 9))
        named = self.mk(job_type="repair", sold_at=datetime.date(2026, 11, 2), name="Mine")
        self.assertEqual(job_names.fill_blank(), 3)
        names = {j.pk: j.name for j in Job.objects.all()}
        self.assertEqual(sorted([names[a.pk], names[b.pk]]), ["Repair 2026.11.02", "Repair 2026.11.02 2"])
        self.assertEqual(names[c.pk], "Re-roof 2025.03.09")
        self.assertEqual(names[named.pk], "Mine")
        self.assertEqual(job_names.fill_blank(), 0)

    def test_page_is_owner_only_and_fills(self):
        j = self.blank(job_type="repair", sold_at=datetime.date(2026, 11, 2))
        r = self.client.get(reverse("name_blank_jobs"))
        self.assertContains(r, "Repair 2026.11.02")
        self.client.post(reverse("name_blank_jobs"))
        j.refresh_from_db()
        self.assertEqual(j.name, "Repair 2026.11.02")
        u = get_user_model().objects.create_user("nobody", password="x", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("name_blank_jobs")).status_code, 403)


class RelabelTests(JobNameTests):
    def test_commercial_and_residential_names_become_the_kind_of_work(self):
        a = self.mk(job_type="commercial", work_type="construction", name="Commercial 2026.11.10")
        b = self.mk(job_type="retail", name="Residential 2026.11.10")
        c = self.mk(job_type="repair", name="Residential 2026.11.10 2")
        d = self.mk(job_type="retail", name="Re-roof 2026.11.10")                     # already right: left alone
        e = self.mk(job_type="retail", name="Garage 2026.11.10")                       # typed by hand: left alone
        self.assertEqual(job_names.relabel(), 3)
        got = {j.pk: j.name for j in Job.objects.all()}
        self.assertEqual(got[a.pk], "General Construction 2026.11.10")
        self.assertEqual(got[c.pk], "Repair 2026.11.10")
        self.assertEqual(got[b.pk], "Re-roof 2026.11.10 2")                            # Re-roof 2026.11.10 is already this customer's
        self.assertEqual((got[d.pk], got[e.pk]), ("Re-roof 2026.11.10", "Garage 2026.11.10"))
        self.assertEqual(job_names.relabel(), 0)

    def test_page_button(self):
        j = self.mk(job_type="repair", name="Commercial 2026.11.10")
        self.assertContains(self.client.get(reverse("name_blank_jobs")), "Repair 2026.11.10")
        self.client.post(reverse("name_blank_jobs"), {"action": "relabel"})
        j.refresh_from_db()
        self.assertEqual(j.name, "Repair 2026.11.10")
