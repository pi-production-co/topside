"""Tests: the one-time 'switch gutter cleanings to PMP' clean-up (r184)."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.urls import reverse

from .. import pmp_scan
from ..models import Job, Note
from .common import PhotoBase


class PmpScanTests(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("pmpboss", "b@x.com", "pw")
        self.client.force_login(self.boss)

    def name(self, job, text, kind="repair"):
        job.name, job.job_type = text, kind
        job.save()

    def test_finds_gutter_cleanings_by_name_and_notes(self):
        self.name(self.job1, "Gutter cleaning")
        self.name(self.job2, "Service call")
        Note.objects.create(job=self.job2, body="Customer wants the gutters cleaned out before fall.")
        found = {r["job"].pk: r["where"] for r in pmp_scan.find()["rows"]}
        self.assertEqual(found, {self.job1.pk: "job name", self.job2.pk: "notes"})

    def test_pmp_word_matches_but_look_alikes_do_not(self):
        for text, hit in (("PMP 2020", True), ("pmp", True), ("Gutter clean out", True), ("Clean gutters", True), ("Gutter replacement", False),
                          ("Gutter guard install", False), ("Roof repair", False), ("Pmpkin patch repair", False)):
            self.assertEqual(bool(pmp_scan.PATTERN.search(text)), hit, text)

    def test_only_repair_and_retail_are_listed(self):
        self.name(self.job1, "Gutter cleaning", "insurance")
        self.name(self.job2, "Gutter cleaning", "pmp")
        self.assertEqual(pmp_scan.find()["rows"], [])

    def test_apply_switches_only_ticked_and_only_repair_retail(self):
        self.name(self.job1, "Gutter cleaning")
        self.name(self.job2, "Gutter cleaning", "commercial")
        r = pmp_scan.apply([self.job1.pk, self.job2.pk])
        self.assertEqual(r, {"changed": 1, "skipped": 1})
        self.job1.refresh_from_db(), self.job2.refresh_from_db()
        self.assertEqual((self.job1.job_type, self.job2.job_type), ("pmp", "commercial"))
        self.assertEqual(self.job1.name, "Gutter cleaning")

    def test_page_lists_then_applies(self):
        self.name(self.job1, "Gutter cleaning")
        r = self.client.get(reverse("pmp_scan"))
        self.assertContains(r, "Find PMP jobs")
        self.assertContains(r, f'value="{self.job1.pk}"')
        r = self.client.post(reverse("pmp_scan"), {"job": [self.job1.pk]}, follow=True)
        self.assertContains(r, "1 job switched to PMP")
        self.job1.refresh_from_db()
        self.assertEqual(self.job1.job_type, "pmp")
        self.assertContains(r, "No Repair or Re-roof jobs look like gutter cleanings")

    def test_nothing_ticked_changes_nothing(self):
        self.name(self.job1, "Gutter cleaning")
        r = self.client.post(reverse("pmp_scan"), {}, follow=True)
        self.assertContains(r, "nothing changed")
        self.job1.refresh_from_db()
        self.assertEqual(self.job1.job_type, "repair")

    def test_needs_permission(self):
        u = get_user_model().objects.create_user("noperm3", "n@x.com", "pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("pmp_scan")).status_code, 403)
