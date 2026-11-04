"""Tests: put the estimator back on jobs imported from Housecall Pro (r273)."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.urls import reverse

from .. import estimator_fix
from ..models import Employee, Estimate
from .common import PhotoBase


class EstimatorFixTests(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("efboss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        self.ann = Employee.objects.create(name="Ann Lee", role="sales")
        self.bo = Employee.objects.create(name="Bo Kim", role="sales")

    def est(self, job, who, status="accepted", version=1, ref=None):
        return Estimate.objects.create(job=job, version=version, status=status, source_ref=ref or f"HCP-E{job.pk}-{version}",
                                       notes=f"Brought in from Housecall Pro estimate 1. Only the total came across. Estimator: {who}.")

    def test_clear_match_ignores_case_and_spacing(self):
        self.est(self.job1, "ann  LEE")
        s = estimator_fix.scan()
        self.assertEqual(s["clear"], {self.job1.pk: self.ann.pk})

    def test_unknown_names_counted_not_matched(self):
        self.est(self.job1, "Zed Gone")
        s = estimator_fix.scan()
        self.assertEqual((s["clear"], s["conflicts"], dict(s["unmatched"])), ({}, {}, {"Zed Gone": 1}))

    def test_two_estimates_two_people_is_a_conflict_accepted_first(self):
        self.est(self.job1, "Bo Kim", "declined", 1)
        self.est(self.job1, "Ann Lee", "accepted", 2)
        s = estimator_fix.scan()
        self.assertEqual(s["conflicts"], {self.job1.pk: [self.ann.pk, self.bo.pk]})

    def test_two_names_on_one_estimate_is_a_conflict(self):
        self.est(self.job1, "Ann Lee, Bo Kim")
        self.assertEqual(list(estimator_fix.scan()["conflicts"]), [self.job1.pk])

    def test_job_with_an_estimator_is_never_touched(self):
        self.job1.sales_rep = self.bo
        self.job1.save()
        self.est(self.job1, "Ann Lee")
        r = estimator_fix.apply(everyone_clear=True)
        self.job1.refresh_from_db()
        self.assertEqual((r["changed"], self.job1.sales_rep), (0, self.bo))

    def test_apply_all_clear(self):
        self.est(self.job1, "Ann Lee")
        self.est(self.job2, "Bo Kim")
        r = estimator_fix.apply(everyone_clear=True)
        self.job1.refresh_from_db(), self.job2.refresh_from_db()
        self.assertEqual((r["changed"], self.job1.sales_rep, self.job2.sales_rep), (2, self.ann, self.bo))

    def test_pick_must_be_a_candidate(self):
        self.est(self.job1, "Ann Lee, Bo Kim")
        stranger = Employee.objects.create(name="Cy Fox", role="sales")
        r = estimator_fix.apply(picks={self.job1.pk: stranger.pk})
        self.assertEqual(r["changed"], 0)
        r = estimator_fix.apply(picks={self.job1.pk: self.bo.pk})
        self.job1.refresh_from_db()
        self.assertEqual((r["changed"], self.job1.sales_rep), (1, self.bo))

    def test_non_imported_estimates_are_ignored(self):
        Estimate.objects.create(job=self.job1, version=1, status="accepted", source_ref="", notes="Estimator: Ann Lee.")
        self.assertEqual(estimator_fix.scan()["clear"], {})

    def test_page_lists_then_applies(self):
        self.est(self.job1, "Ann Lee")
        self.est(self.job2, "Ann Lee, Bo Kim")
        r = self.client.get(reverse("estimator_fix"))
        self.assertContains(r, "Put estimators back")
        self.assertContains(r, "1 job with a clear answer")
        r = self.client.post(reverse("estimator_fix"), {"all_clear": "1", f"pick_{self.job2.pk}": str(self.bo.pk)}, follow=True)
        self.assertContains(r, "filled in on 2 jobs")
        self.job2.refresh_from_db()
        self.assertEqual(self.job2.sales_rep, self.bo)

    def test_page_needs_permission(self):
        self.client.force_login(get_user_model().objects.create_user("nobody", password="pw", is_staff=True))
        self.assertEqual(self.client.get(reverse("estimator_fix")).status_code, 403)
