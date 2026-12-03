"""Tests (r394): everyone who worked on a job, by role, on the job page and in the Job credit report."""
from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from core import job_team
from core.models import Employee, Inspection, Job, JobPerson, StageDefinition

from .common import EstimateBase


class TeamBase(EstimateBase):
    def setUp(self):
        super().setUp()
        self.sam = Employee.objects.create(name="Sam Reyes", role="sales")
        self.ivy = Employee.objects.create(name="Ivy Inspector", role="sales")
        self.tom = Employee.objects.create(name="Tom Service", role="laborer")
        self.pat = Employee.objects.create(name="Pat Nolan", role="pm")
        self.job.sales_rep, self.job.project_manager, self.job.sold_at, self.job.contract_total_cents = self.sam, self.pat, date(2026, 5, 1), 1_200_000
        self.job.save()


class TheTeam(TeamBase):
    def test_the_team_reads_the_job_inspections_and_people_added(self):
        Inspection.objects.create(job=self.job, inspector=self.ivy)
        JobPerson.objects.create(job=self.job, employee=self.tom, role="service", note="warranty visit")
        JobPerson.objects.create(job=self.job, employee=self.sam, role="estimator")          # same as the job's own Estimator: listed once
        t = job_team.team(self.job)
        self.assertEqual([(x["name"], x["role"], x["source"]) for x in t],
                         [("Sam Reyes", "estimator", "job"), ("Ivy Inspector", "inspector", "inspection"), ("Tom Service", "service", "added"), ("Pat Nolan", "pm", "job")])

    def test_changing_the_estimator_on_the_job_changes_the_team(self):
        self.job.sales_rep = self.ivy
        self.job.save()
        self.assertIn(("Ivy Inspector", "estimator"), [(x["name"], x["role"]) for x in job_team.team(self.job)])
        self.assertNotIn("Sam Reyes", [x["name"] for x in job_team.team(self.job)])


class JobPageCard(TeamBase):
    def url(self):
        return reverse("job_overview", args=[self.job.pk])

    def test_the_card_lists_everyone_and_offers_to_add(self):
        JobPerson.objects.create(job=self.job, employee=self.tom, role="service")
        r = self.client.get(self.url())
        self.assertContains(r, 'id="jo-team"')
        self.assertContains(r, "Tom Service")
        self.assertContains(r, ">Service tech</span>", html=False)
        self.assertContains(r, 'id="jo-team-add"')
        self.assertContains(r, '<option value="inspector" selected>Site inspector</option>', html=False)

    def test_add_and_remove(self):
        r = self.client.post(reverse("job_team_add", args=[self.job.pk]), {"employee": self.ivy.pk, "role": "inspector", "note": "first walk"})
        self.assertRedirects(r, self.url() + "#jo-team", fetch_redirect_response=False)
        p = JobPerson.objects.get()
        self.assertEqual((p.employee, p.role, p.note), (self.ivy, "inspector", "first walk"))
        self.client.post(reverse("job_team_add", args=[self.job.pk]), {"employee": self.ivy.pk, "role": "inspector"})
        self.assertEqual(JobPerson.objects.count(), 1)                                      # not twice
        self.client.post(reverse("job_team_add", args=[self.job.pk]), {"employee": self.sam.pk, "role": "estimator"})
        self.assertEqual(JobPerson.objects.count(), 1)                                      # already the job's Estimator
        self.client.post(reverse("job_team_remove", args=[p.pk]))
        self.assertFalse(JobPerson.objects.exists())

    def test_people_who_cannot_change_jobs_see_the_list_but_cannot_change_it(self):
        u = get_user_model().objects.create_user("viewer", password="pw", is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename="view_job", content_type__app_label="core"))
        self.client.force_login(u)
        r = self.client.get(self.url())
        self.assertContains(r, "Sam Reyes")
        self.assertNotContains(r, 'id="jo-team-add"')
        self.assertEqual(self.client.post(reverse("job_team_add", args=[self.job.pk]), {"employee": self.ivy.pk, "role": "inspector"}).status_code, 403)


class Credit(TeamBase):
    def setUp(self):
        super().setUp()
        Inspection.objects.create(job=self.job, inspector=self.ivy)
        JobPerson.objects.create(job=self.job, employee=self.ivy, role="other")
        other = Job.objects.create(site=self.job.site, primary_contact=self.contact, stage=StageDefinition.objects.get(key="lead"), sales_rep=self.ivy,
                                   sold_at=date(2025, 3, 1), contract_total_cents=500_000)
        self.other = other

    def test_each_person_gets_each_job_once_with_their_roles(self):
        d = job_team.credit(start=date(2026, 1, 1))
        by = {p["name"]: p for p in d["people"]}
        self.assertEqual(d["job_count"], 1)
        self.assertEqual(by["Ivy Inspector"]["jobs"], 1)
        self.assertEqual(by["Ivy Inspector"]["contract_cents"], 1_200_000)
        self.assertEqual(by["Ivy Inspector"]["roles"]["inspector"], 1)
        self.assertEqual(by["Ivy Inspector"]["rows"][0]["roles"], "Site inspector, Other")
        self.assertEqual(set(by), {"Sam Reyes", "Ivy Inspector", "Pat Nolan"})

    def test_the_period_role_and_person_filters(self):
        self.assertEqual(job_team.credit(start=date(2025, 1, 1), end=date(2025, 12, 31))["people"][0]["name"], "Ivy Inspector")
        self.assertEqual([p["name"] for p in job_team.credit(role="pm")["people"]], ["Pat Nolan"])
        self.assertEqual(job_team.credit(employee_id=self.ivy.pk)["people"][0]["jobs"], 2)

    def test_the_page_and_csv(self):
        r = self.client.get(reverse("job_credit") + "?start=2026-01-01&end=")
        self.assertContains(r, "<h1>Job credit</h1>", html=False)
        self.assertContains(r, f'id="credit-{self.ivy.pk}"')
        r = self.client.get(reverse("job_credit") + "?start=&end=&format=csv")
        body = r.content.decode()
        self.assertIn("Ivy Inspector,\"Site inspector, Other\"", body)
        self.assertIn("12000.00", body)

    def test_it_is_in_the_reports_menu_and_hub(self):
        self.assertContains(self.client.get(reverse("money_hub")), reverse("job_credit"))

    def test_the_report_builder_can_filter_jobs_by_anyone_on_them(self):
        base = reverse("report_builder") + "?subject=jobs&c=number&ff=anyone&fo=is&fv="
        r = self.client.get(base + str(self.tom.pk))
        self.assertContains(r, "0 rows")
        r = self.client.get(base + str(self.ivy.pk))
        self.assertContains(r, "2 rows")
        self.assertContains(self.client.get(reverse("report_builder") + "?subject=jobs"), "Anyone on the job (any role)")
