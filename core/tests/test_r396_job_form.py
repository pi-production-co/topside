"""Tests (r396): the Add job form asks one Job type, Residential or Commercial, and Insurance claim. The stored job type (stages,
insurance steps) is worked out from them; Retail is never shown; the suggested name follows the Job type."""
from django.urls import reverse
from django.utils import timezone

from core import job_class, job_names
from core.models import Job, StageDefinition

from .common import EstimateBase
from .test_return_to import form_data as _form_data


def form_data(response):
    """As the form sends it back; a ticked switch box comes back as "on"."""
    return {k: ("on" if v is None else v) for k, v in _form_data(response).items()}

J, W, C = Job.JobType, Job.WorkType, Job.CustomerType


class TheRule(EstimateBase):
    def test_stored_type_from_the_three_questions(self):
        f = job_class.job_type_for
        self.assertEqual(f(W.REROOF, C.RESIDENTIAL, False), J.RETAIL)
        self.assertEqual(f(W.REROOF, C.RESIDENTIAL, True), J.INSURANCE)
        self.assertEqual(f(W.REPAIR, C.COMMERCIAL, True), J.INSURANCE)            # insurance wins: it brings the insurance stages
        self.assertEqual(f(W.PMP, C.COMMERCIAL, False), J.PMP)
        self.assertEqual(f(W.REPAIR, C.RESIDENTIAL, False), J.REPAIR)
        self.assertEqual(f(W.REROOF, C.COMMERCIAL, False), J.COMMERCIAL)
        self.assertEqual(f(W.CONSTRUCTION, C.RESIDENTIAL, False), J.CONSTRUCTION)

    def test_retail_is_never_shown(self):
        self.assertNotIn("Retail", dict(J.choices).values())
        self.assertNotIn("Retail", dict(StageDefinition.AppliesTo.choices).values())

    def test_a_suggested_name_follows_the_type_but_a_typed_one_is_kept(self):
        self.assertEqual(job_names.follow_type("Re-roof 2026.12.04", "pmp"), "PMP 2026.12.04")
        self.assertEqual(job_names.follow_type("Re-roof 2026.12.04", "construction"), "General Construction 2026.12.04")
        self.assertEqual(job_names.follow_type("Smith garage", "pmp"), "Smith garage")


class AddJobPage(EstimateBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("admin:core_job_add")

    def test_customer_and_address_come_first_and_the_extras_wait(self):
        r = self.client.get(self.url)
        html = r.content.decode()
        self.assertLess(html.index('name="primary_contact"'), html.index('name="work_type"'))
        self.assertLess(html.index('name="site"'), html.index('name="work_type"'))
        self.assertContains(r, 'name="is_insurance"')
        for gone in ('name="job_type"', 'name="contract_total_cents"', 'name="is_callback"', 'name="needs_materials"', "Save the job first"):
            self.assertNotContains(r, gone)
        self.assertEqual(r.context["adminform"].form.initial["customer_type"], C.RESIDENTIAL)
        first = StageDefinition.objects.filter(applies_to__in=("both", "retail")).exclude(key="lost").order_by("sort_order").first()
        self.assertEqual(r.context["adminform"].form.initial["stage"], first.pk)

    def test_job_type_is_required(self):
        data = form_data(self.client.get(self.url))
        data.update(primary_contact=self.contact.pk, site=self.job.site.pk)
        data.pop("work_type", None)
        r = self.client.post(self.url, data)
        self.assertEqual(r.status_code, 200)
        self.assertIn("work_type", r.context["adminform"].form.errors)

    def test_pmp_job_gets_the_pmp_name_and_type(self):
        data = form_data(self.client.get(self.url))
        data.update(primary_contact=self.contact.pk, site=self.job.site.pk, work_type="pmp", customer_type="commercial")
        before = set(Job.objects.values_list("pk", flat=True))
        r = self.client.post(self.url, data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["adminform"].form.errors)
        job = Job.objects.exclude(pk__in=before).get()
        self.assertEqual((job.job_type, job.work_type, job.customer_type), (J.PMP, W.PMP, C.COMMERCIAL))
        self.assertEqual(job.name, f"PMP {timezone.localdate():%Y.%m.%d}")

    def test_insurance_tick_makes_an_insurance_job(self):
        data = form_data(self.client.get(self.url))
        data.update(primary_contact=self.contact.pk, site=self.job.site.pk, work_type="reroof", customer_type="residential", is_insurance="on")
        before = set(Job.objects.values_list("pk", flat=True))
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        job = Job.objects.exclude(pk__in=before).get()
        self.assertTrue(job.is_insurance)
        self.assertEqual(job.track, "insurance")


class EditJobPage(EstimateBase):
    def edit_url(self, job):
        return reverse("admin:core_job_change", args=[job.pk]) + "?edit=1"

    def test_an_old_job_shows_its_best_guess_and_keeps_its_type_when_nothing_changes(self):
        Job.objects.filter(pk=self.job.pk).update(job_type=J.COMMERCIAL, work_type="", customer_type="")
        r = self.client.get(self.edit_url(self.job))
        form = r.context["adminform"].form
        self.assertEqual((form.initial["work_type"], form.initial["customer_type"], form.initial["is_insurance"]), (W.REROOF, C.COMMERCIAL, False))
        self.assertContains(r, 'name="contract_total_cents"')                # money is there once the job exists
        self.assertEqual(self.client.post(self.edit_url(self.job), form_data(r)).status_code, 302)
        self.job.refresh_from_db()
        self.assertEqual((self.job.job_type, self.job.work_type, self.job.customer_type), (J.COMMERCIAL, W.REROOF, C.COMMERCIAL))

    def test_ticking_insurance_on_an_existing_job(self):
        Job.objects.filter(pk=self.job.pk).update(job_type=J.RETAIL, work_type=W.REROOF, customer_type=C.RESIDENTIAL)
        data = form_data(self.client.get(self.edit_url(self.job)))
        data["is_insurance"] = "on"
        self.assertEqual(self.client.post(self.edit_url(self.job), data).status_code, 302)
        self.job.refresh_from_db()
        self.assertEqual(self.job.job_type, J.INSURANCE)


class JobsList(EstimateBase):
    def test_job_type_column_insurance_filter_and_old_links(self):
        Job.objects.filter(pk=self.job.pk).update(job_type=J.INSURANCE, work_type=W.REROOF)
        url = reverse("admin:core_job_changelist")
        r = self.client.get(url + "?show=all")
        self.assertContains(r, "Re-roof · Insurance")
        self.assertNotContains(r, "Retail")
        self.assertEqual(self.client.get(url + "?show=all&insurance=yes").status_code, 200)
        self.assertEqual(self.client.get(url + "?show=all&job_type__exact=retail").status_code, 200)       # a saved filter from before
