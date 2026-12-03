"""Tests: the Estimator wording and the "Jobs missing people" list (A0)."""
# ruff: noqa
from datetime import date, timedelta

from django.urls import reverse
from django.utils import timezone

from .. import attention, dashboard as dash, job_people
from ..models import Crew, Employee, Job, ScheduleEntry
from .common import PhotoBase


class PeopleBase(PhotoBase):
    def setUp(self):
        super().setUp()
        ScheduleEntry.objects.all().delete()
        self.pm = Employee.objects.create(name="Pam Manager", role="pm")

    def gap_for(self, job):
        return next((r for r in job_people.gaps() if r["job"].pk == job.pk), None)

    def work_visit(self, job, crew=None, **kw):
        s = self.n + timedelta(days=3)
        return ScheduleEntry.objects.create(job=job, kind=kw.pop("kind", "install"), starts_at=s, ends_at=s + timedelta(hours=8), assigned_crew=crew, **kw)


class GapRuleTests(PeopleBase):
    def test_open_job_without_estimator_is_listed(self):
        row = self.gap_for(self.job1)
        self.assertEqual(row["missing"], ["estimator"])
        self.job1.sales_rep = self.rep
        self.job1.save()
        self.assertIsNone(self.gap_for(self.job1))

    def test_pm_only_needed_once_sold(self):
        self.job1.sales_rep = self.rep
        self.job1.save()
        self.assertIsNone(self.gap_for(self.job1))
        self.job1.sold_at = date(2026, 10, 1)
        self.job1.save()
        self.assertEqual(self.gap_for(self.job1)["missing"], ["pm"])
        self.job1.project_manager = self.pm
        self.job1.save()
        self.assertIsNone(self.gap_for(self.job1))

    def test_work_visit_with_nobody_on_it(self):
        self.job1.sales_rep = self.rep
        self.job1.save()
        v = self.work_visit(self.job1)
        self.assertEqual(self.gap_for(self.job1)["missing"], ["crew"])
        v.assigned_crew = self.crew
        v.save()
        self.assertIsNone(self.gap_for(self.job1))

    def test_named_people_or_a_sub_count_as_staffed(self):
        self.job1.sales_rep = self.rep
        self.job1.save()
        v = self.work_visit(self.job1)
        v.employees.set([self.al])
        self.assertIsNone(self.gap_for(self.job1))

    def test_estimate_visits_deliveries_and_finished_work_do_not_count(self):
        self.job1.sales_rep = self.rep
        self.job1.save()
        self.work_visit(self.job1, kind="estimate")
        self.work_visit(self.job1, kind="delivery")
        self.work_visit(self.job1, kind="install", status="cancelled")
        self.work_visit(self.job1, kind="install", status="done")
        self.assertIsNone(self.gap_for(self.job1))

    def test_closed_and_pmp_jobs_are_left_out(self):
        paid = self.job("paid", name="Done Deal", address="1 Paid St")
        lost = self.job("lost", name="Lost Lou", address="2 Lost St")
        pmp = self.job("scheduled", name="Plan Pat", address="3 Plan St", job_type="pmp")
        ids = {r["job"].pk for r in job_people.gaps()}
        self.assertNotIn(paid.pk, ids)
        self.assertNotIn(lost.pk, ids)
        self.assertNotIn(pmp.pk, ids)
        self.assertIn(self.job1.pk, ids)

    def test_most_gaps_first(self):
        self.job2.sold_at = date(2026, 10, 1)
        self.job2.save()
        self.work_visit(self.job2)
        rows = job_people.gaps()
        self.assertEqual(rows[0]["job"].pk, self.job2.pk)
        self.assertEqual(rows[0]["missing"], ["estimator", "pm", "crew"])


class PageTests(PeopleBase):
    def test_page_lists_jobs_for_the_owner(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("job_people"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Hayes")
        self.assertContains(r, "No estimator")

    def test_all_clear_message(self):
        for j in Job.objects.all():
            j.sales_rep = self.rep
            j.save()
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("job_people")), "All clear")

    def test_crew_member_without_job_permission_is_refused(self):
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("job_people")).status_code, 403)

    def test_dashboard_attention_item_links_to_the_page(self):
        d = dash.build_dashboard()
        items = {i["key"]: i for i in attention.build_attention(d, people=True, urls={"job_people": "/app/jobs/missing-people/"})}
        self.assertIn("jobs_missing_people", items)
        self.assertEqual(items["jobs_missing_people"]["url"], "/app/jobs/missing-people/")
        self.assertFalse([i for i in attention.build_attention(d) if i["key"] == "jobs_missing_people"])


class WordingTests(PeopleBase):
    def test_job_field_is_labelled_estimator(self):
        self.assertEqual(Job._meta.get_field("sales_rep").verbose_name, "Estimator")

    def test_job_overview_says_estimator(self):
        self.job1.sales_rep = self.rep
        self.job1.save()
        self.client.force_login(self.boss)
        html = self.client.get(reverse("job_overview", args=[self.job1.pk])).content.decode()
        self.assertIn('<span class="jo-role">Estimator</span>', html)          # r394: in the People on this job card
        self.assertNotIn("<dt>Sales rep</dt>", html)
