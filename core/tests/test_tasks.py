"""Tests: tasks, task templates by stage, My tasks, the job card, crew access, report builder subject, demo data (r166)."""
# ruff: noqa
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import attention, dashboard as dash, demo_pipeline, pipeline, report_builder as rb, roles, tasks
from ..models import Employee, JobStageHistory, Task, TaskTemplate, TaskTemplateItem
from .common import PhotoBase


class TaskBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.pm = Employee.objects.create(name="Pam Manager", role="pm")
        self.job1.sales_rep, self.job1.project_manager = self.rep, self.pm
        self.job1.save()
        self.tpl = TaskTemplate.objects.create(name="Kickoff", stage=self.s["contracted"])
        TaskTemplateItem.objects.create(template=self.tpl, title="Order materials", days_after=2, assign_to="project_manager", sort_order=1)
        TaskTemplateItem.objects.create(template=self.tpl, title="Call the customer", days_after=0, assign_to="sales_rep", sort_order=0)
        TaskTemplateItem.objects.create(template=self.tpl, title="Pull the permit", days_after=3, employee=self.al, sort_order=2)

    def task(self, title="Do it", **kw):
        return Task.objects.create(title=title, **kw)


class TemplateTests(TaskBase):
    def test_moving_into_the_stage_adds_the_tasks(self):
        pipeline.move_job(self.job1, self.s["contracted"].pk, self.boss)
        got = {t.title: t for t in Task.objects.filter(job=self.job1)}
        self.assertEqual(set(got), {"Order materials", "Call the customer", "Pull the permit"})
        self.assertEqual(got["Order materials"].assigned_to, self.pm)
        self.assertEqual(got["Call the customer"].assigned_to, self.rep)
        self.assertEqual(got["Pull the permit"].assigned_to, self.al)          # a named person beats the role
        self.assertEqual(got["Order materials"].due_on, self.today + timedelta(days=2))
        self.assertEqual(got["Call the customer"].due_on, self.today)

    def test_entering_the_stage_again_does_not_duplicate(self):
        pipeline.move_job(self.job1, self.s["contracted"].pk, self.boss)
        pipeline.move_job(self.job1, self.s["scheduled"].pk, self.boss)
        pipeline.move_job(self.job1, self.s["contracted"].pk, self.boss)
        self.assertEqual(Task.objects.filter(job=self.job1).count(), 3)

    def test_undo_removes_what_the_move_added_but_not_finished_tasks(self):
        res = pipeline.move_job(self.job1, self.s["contracted"].pk, self.boss)
        tasks.set_done(Task.objects.get(title="Call the customer"), self.boss)
        pipeline.undo_move(res["undo"])
        self.assertEqual(list(Task.objects.filter(job=self.job1).values_list("title", flat=True)), ["Call the customer"])

    def test_inactive_template_adds_nothing_and_unassigned_item_is_allowed(self):
        self.tpl.active = False
        self.tpl.save()
        pipeline.move_job(self.job1, self.s["contracted"].pk, self.boss)
        self.assertFalse(Task.objects.exists())
        self.tpl.active = True
        self.tpl.save()
        self.job2.sales_rep = None
        self.job2.save()
        pipeline.move_job(self.job2, self.s["contracted"].pk, self.boss)
        self.assertIsNone(Task.objects.get(job=self.job2, title="Call the customer").assigned_to)

    def test_a_new_job_in_a_template_stage_gets_its_tasks(self):
        job = self.job("contracted", name="New Folk", address="1 New St")
        JobStageHistory.objects.create(job=job, to_stage=job.stage)
        self.assertEqual(Task.objects.filter(job=job).count(), 3)


class LogicTests(TaskBase):
    def test_buckets_and_counts(self):
        t = self.today
        a = self.task("late", due_on=t - timedelta(days=2), assigned_to=self.al)
        b = self.task("now", due_on=t, assigned_to=self.al)
        c = self.task("soon", due_on=t + timedelta(days=3), assigned_to=self.al)
        d = self.task("far", due_on=t + timedelta(days=30), assigned_to=self.al)
        e = self.task("nodate", assigned_to=self.al)
        f = self.task("finished", due_on=t, assigned_to=self.al)
        tasks.set_done(f, self.boss)
        out = tasks.buckets(Task.objects.all(), t)
        self.assertEqual([x.title for x in out["overdue"]], ["late"])
        self.assertEqual([x.title for x in out["today"]], ["now"])
        self.assertEqual([x.title for x in out["soon"]], ["soon"])
        self.assertEqual([x.title for x in out["later"]], ["far"])
        self.assertEqual([x.title for x in out["nodate"]], ["nodate"])
        self.assertEqual([x.title for x in out["done"]], ["finished"])
        self.assertEqual(tasks.counts_for(self.al, t), {"overdue": 1, "today": 1})
        tasks.set_done(f, self.boss, done=False)
        self.assertIsNone(Task.objects.get(pk=f.pk).done_at)

    def test_workload_lists_busiest_first_with_nobody_row(self):
        self.task("a", assigned_to=self.al, due_on=self.today - timedelta(days=1))
        self.task("b", assigned_to=self.al)
        self.task("c")
        rows = tasks.workload(self.today)
        self.assertEqual([r["name"] for r in rows], ["Al Laborer", "Nobody yet"])
        self.assertEqual((rows[0]["open"], rows[0]["overdue"]), (2, 1))


class PageTests(TaskBase):
    def test_crew_sees_only_their_own_tasks_and_cannot_widen_it(self):
        mine = self.task("My ladder check", assigned_to=self.al, due_on=self.today)
        self.task("Someone elses job", assigned_to=self.cy)
        self.client.force_login(self.al_user)
        r = self.client.get(reverse("tasks"))
        self.assertContains(r, "My ladder check")
        self.assertNotContains(r, "Someone elses")
        r = self.client.get(reverse("tasks") + "?who=all")                  # asking for everyone's changes nothing
        self.assertNotContains(r, "Someone elses")
        self.assertNotContains(r, 'id="tk-add"')                           # and they cannot add tasks

    def test_crew_can_finish_their_own_but_not_others_and_cannot_add_or_delete(self):
        mine = self.task("Mine", assigned_to=self.al, due_on=self.today)
        theirs = self.task("Theirs", assigned_to=self.cy)
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.post(reverse("task_done", args=[mine.pk])).status_code, 302)
        self.assertIsNotNone(Task.objects.get(pk=mine.pk).done_at)
        self.client.post(reverse("task_done", args=[mine.pk]), {"done": "0"})
        self.assertIsNone(Task.objects.get(pk=mine.pk).done_at)
        self.assertEqual(self.client.post(reverse("task_done", args=[theirs.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("task_add"), {"title": "x"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("task_delete", args=[mine.pk])).status_code, 403)

    def test_a_login_with_no_employee_and_no_permission_is_refused(self):
        u = get_user_model().objects.create_user("nobody", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("tasks")).status_code, 403)

    def test_office_sees_everyone_adds_and_deletes(self):
        self.task("Als task", assigned_to=self.al, due_on=self.today - timedelta(days=1))
        self.task("Unowned task")
        self.client.force_login(self.office)
        r = self.client.get(reverse("tasks") + "?who=all")
        self.assertContains(r, "Als task")
        self.assertContains(r, "Unowned task")
        self.assertContains(r, 'id="tk-workload"')
        r = self.client.get(reverse("tasks") + f"?who={self.al.pk}")
        self.assertContains(r, "Als task")
        self.assertNotContains(r, "Unowned task")
        r = self.client.post(reverse("task_add"), {"title": "Call the supplier", "assigned_to": self.al.pk, "due": self.today.isoformat(), "job_number": self.job1.job_number})
        self.assertEqual(r.status_code, 302)
        t = Task.objects.get(title="Call the supplier")
        self.assertEqual((t.assigned_to, t.job, t.due_on), (self.al, self.job1, self.today))
        self.assertEqual(self.client.post(reverse("task_delete", args=[t.pk])).status_code, 302)
        self.assertFalse(Task.objects.filter(pk=t.pk).exists())

    def test_add_rejects_bad_input_and_outside_redirects(self):
        self.client.force_login(self.office)
        for bad in ({"title": ""}, {"title": "x", "due": "13/45/2026"}, {"title": "x", "job_number": "NOPE-1"}):
            self.client.post(reverse("task_add"), bad)
        self.assertFalse(Task.objects.exists())
        r = self.client.post(reverse("task_add"), {"title": "ok", "next": "https://evil.example/"})
        self.assertEqual(r["Location"], reverse("tasks"))
        r = self.client.post(reverse("task_add"), {"title": "ok2", "next": "//evil.example/"})
        self.assertEqual(r["Location"], reverse("tasks"))
        r = self.client.post(reverse("task_add"), {"title": "ok3", "next": "/app/my-work/"})
        self.assertEqual(r["Location"], "/app/my-work/")

    def test_sales_may_add_but_not_delete(self):
        t = self.task("x", assigned_to=self.rep)
        self.client.force_login(self.sales)
        self.assertEqual(self.client.post(reverse("task_add"), {"title": "From sales"}).status_code, 302)
        self.assertEqual(self.client.post(reverse("task_delete", args=[t.pk])).status_code, 403)

    def test_job_overview_card(self):
        self.task("Order the dumpster", job=self.job1, assigned_to=self.pm, due_on=self.today)
        self.client.force_login(self.office)
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(r, 'id="jo-tasks"')
        self.assertContains(r, "Order the dumpster")
        self.assertContains(r, 'id="jo-task-add"')
        r = self.client.post(reverse("task_add"), {"title": "From the card", "job": self.job1.pk, "next": reverse("job_overview", args=[self.job1.pk]) + "#jo-tasks"})
        self.assertTrue(r["Location"].endswith("#jo-tasks"))
        self.assertTrue(Task.objects.filter(title="From the card", job=self.job1).exists())

    def test_my_day_banner_and_my_work_tile(self):
        self.task("Due today", assigned_to=self.al, due_on=self.today)
        self.task("Late", assigned_to=self.al, due_on=self.today - timedelta(days=3))
        self.client.force_login(self.al_user)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, 'id="md-tasks"')
        self.assertContains(r, "1 due today and 1 overdue")

    def test_dashboard_attention_lists_overdue_tasks(self):
        self.task("Late", assigned_to=self.al, due_on=self.today - timedelta(days=3))
        d = dash.build_dashboard()
        items = attention.build_attention(d, tasks=True, urls={"tasks": "/app/tasks/?who=all"})
        item = next(i for i in items if i["key"] == "tasks_overdue")
        self.assertEqual(item["count"], 1)
        self.assertFalse(any(i["key"] == "tasks_overdue" for i in attention.build_attention(d)))
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)


class RolesAndReportTests(TaskBase):
    def test_role_defaults(self):
        roles.ensure_groups()
        has = lambda role, code: ("core", code) in roles.codenames(role)
        for role in ("owner", "office"):
            self.assertTrue(has(role, "delete_task") and has(role, "add_tasktemplate"))
        for role in ("sales", "pm", "dispatcher"):
            self.assertTrue(has(role, "add_task") and not has(role, "delete_task"))
        for role in ("crew_lead", "laborer", "warehouse"):
            self.assertFalse(has(role, "view_task"))

    def test_report_builder_subject(self):
        self.task("late", assigned_to=self.al, job=self.job1, due_on=self.today - timedelta(days=2))
        self.task("fine", assigned_to=self.al, due_on=self.today + timedelta(days=2))
        done = self.task("finished", assigned_to=self.cy, due_on=self.today - timedelta(days=5))
        tasks.set_done(done, self.boss)
        out = rb.build(rb.clean({"subject": ["tasks"], "ff": ["late"], "fo": ["yes"], "fv": [""]}))
        self.assertEqual([r["cells"][0] for r in out["rows"]], ["late"])
        out = rb.build(rb.clean({"subject": ["tasks"], "group": ["rep"], "ff": ["done"], "fo": ["no"], "fv": [""]}))
        self.assertEqual({g["name"]: g["count"] for g in out["groups"]}, {"Al Laborer": 2})
        self.client.force_login(self.office)
        self.assertContains(self.client.get(reverse("report_builder") + "?subject=tasks"), "Tasks")
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("report_builder") + "?subject=tasks").status_code, 403)


class DemoTaskTests(TaskBase):
    def test_demo_tasks_and_rerun(self):
        n = demo_pipeline.add_tasks(self.today)
        self.assertGreaterEqual(n, 4)
        self.assertEqual(demo_pipeline.add_tasks(self.today), n)               # twice changes nothing
        self.assertEqual(TaskTemplate.objects.filter(name__in=["Contracted: kickoff", "Complete: wrap-up"]).count(), 2)
        self.assertTrue(Task.objects.filter(due_on__lt=self.today, done_at__isnull=True).exists() or Task.objects.filter(due_on=self.today).exists())
