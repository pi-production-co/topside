"""Tests: job kits (core/jobkit.py, Setup > Job kits, the Job kit card)."""
# ruff: noqa
from django.urls import reverse

from .. import jobkit
from ..models import (ChecklistTemplate, ChecklistTemplateItem, JobChecklist, JobKit, JobKitUse, JobPhase, MaterialTemplate, MaterialTemplateItem,
                      PhaseTemplate, PhaseTemplateItem, Task, TaskTemplate, TaskTemplateItem)
from .common import DashboardBase


class KitBase(DashboardBase):
    def setUp(self):
        super().setUp()
        self.j = self.job("estimate", "Kit roof", "9 Elm St")
        self.cl = ChecklistTemplate.objects.create(name="Walkthrough")
        ChecklistTemplateItem.objects.create(template=self.cl, text="Check ridge")
        tt = TaskTemplate.objects.create(name="Order stuff", stage=self.s["estimate"])
        TaskTemplateItem.objects.create(template=tt, title="Call supplier", days_after=1)
        pt = PhaseTemplate.objects.create(name="Reroof")
        PhaseTemplateItem.objects.create(template=pt, name="Tear off", days=1)
        PhaseTemplateItem.objects.create(template=pt, name="Dry in", days=1)
        mt = MaterialTemplate.objects.create(name="Shingles")
        MaterialTemplateItem.objects.create(template=mt, description="Shingles", quantity=30, unit="sq")
        self.kit = JobKit.objects.create(name="Standard re-roof", phase_template=pt, material_template=mt)
        self.kit.checklists.add(self.cl)
        self.kit.task_templates.add(tt)


class ApplyTests(KitBase):
    def test_adds_all_four_and_does_not_double(self):
        r = jobkit.apply(self.j, self.kit, user=self.boss)
        self.assertEqual(len(r["added"]), 4)
        self.assertEqual(JobChecklist.objects.filter(job=self.j).count(), 1)
        self.assertEqual(Task.objects.filter(job=self.j, title="Call supplier").count(), 1)
        self.assertEqual(JobPhase.objects.filter(job=self.j).count(), 2)
        self.assertEqual(JobKitUse.objects.filter(job=self.j).count(), 1)
        with self.assertRaises(jobkit.KitError):
            jobkit.apply(self.j, self.kit, user=self.boss)
        self.assertEqual(JobChecklist.objects.filter(job=self.j).count(), 1)
        self.assertEqual(JobPhase.objects.filter(job=self.j).count(), 2)

    def test_part_choice(self):
        r = jobkit.apply(self.j, self.kit, user=self.boss, parts=["tasks"])
        self.assertEqual(len(r["added"]), 1)
        self.assertEqual(JobChecklist.objects.filter(job=self.j).count(), 0)

    def test_empty_kit_errors(self):
        with self.assertRaises(jobkit.KitError):
            jobkit.apply(self.j, JobKit.objects.create(name="Empty"), user=self.boss)

    def test_type_ordering(self):
        other = JobKit.objects.create(name="AAA other", job_type="repair")
        self.kit.job_type = self.j.job_type
        self.kit.save()
        self.assertEqual(jobkit.kits_for(self.j)[0], self.kit)


class PageTests(KitBase):
    def test_page_and_apply(self):
        url = reverse("job_overview", args=[self.j.pk])
        self.assertContains(self.client.get(url), "Standard re-roof")
        r = self.client.post(reverse("job_kit_apply", args=[self.j.pk]), {"kit": self.kit.pk, "start_on": "2026-11-09"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(JobPhase.objects.filter(job=self.j).count(), 2)
        self.assertContains(self.client.get(url), "Standard re-roof")

    def test_bad_input_and_permissions(self):
        r = self.client.post(reverse("job_kit_apply", args=[self.j.pk]), {"kit": "x", "start_on": "nope"}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.limited_user("view_job")
        r = self.client.post(reverse("job_kit_apply", args=[self.j.pk]), {"kit": self.kit.pk})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(JobKitUse.objects.count(), 0)

    def test_admin_pages(self):
        self.assertEqual(self.client.get(reverse("admin:core_jobkit_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:core_jobkit_add")).status_code, 200)
