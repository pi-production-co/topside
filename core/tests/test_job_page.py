"""Tests: the job page's title, production summary, section tabs, Needs attention list and roof panel (r374)."""
# ruff: noqa
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from .. import job_status as js
from ..models import Estimate, Job, JobPhase, Task
from .test_deliveries import DeliveryBase


class PageBase(DeliveryBase):
    def limited_user(self, *codenames):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Permission
        u = get_user_model().objects.create_user("limited", password="pw", is_staff=True)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=codenames))
        return u

    def page(self, user=None, job=None):
        self.client.force_login(user or self.office)
        r = self.client.get(reverse("job_overview", args=[(job or self.job1).pk]))
        self.assertEqual(r.status_code, 200)
        return r

    def sell(self, job=None):
        return Estimate.objects.create(job=job or self.job1, version=1, status="accepted", accepted_at=timezone.now())

    def item(self, r, key):
        """The <li> of one Needs attention item, or ''."""
        html = r.content.decode()
        start = html.find(f'id="jo-att-{key}"')
        return html[start:html.find("</li>\n", start)] if start >= 0 else ""


class Header(PageBase):
    def test_the_job_name_is_the_title_with_the_number_beside_it(self):
        self.job1.name = "Hayes re-roof"
        self.job1.save()
        r = self.page()
        self.assertContains(r, "<h1>Hayes re-roof</h1>", html=False)
        self.assertContains(r, f'<span class="jo-num" title="Job number">{self.job1.job_number}</span>')
        self.assertNotContains(r, 'id="jo-history"')                   # History stays with the people who could open it before
        self.assertContains(self.page(self.boss), 'id="jo-history"')

    def test_falls_back_to_the_job_number(self):
        Job.objects.filter(pk=self.job1.pk).update(name="")
        r = self.page()
        self.assertContains(r, f"<h1>{self.job1.job_number}</h1>")
        self.assertNotContains(r, 'class="jo-num"')

    def test_tabs_keep_their_counts_and_mark_the_overview(self):
        r = self.page()
        self.assertContains(r, 'id="jo-tabs"')
        self.assertContains(r, '<a href="#jo-overview" class="on" aria-current="page" data-tab="overview">Overview</a>')
        self.assertContains(r, '<a href="#jo-notes">Notes <small>')
        self.assertContains(r, reverse("admin:core_job_change", args=[self.job1.pk]) + "?edit=1#time_entries")


class Summary(PageBase):
    def test_plain_states_when_nothing_is_set(self):
        self.sell()
        r = self.page()
        self.assertContains(r, '<div id="jo-sum-owner"><dt>Project manager</dt><dd><span class="jo-flag warn">Unassigned</span>')
        self.assertContains(r, "No visit scheduled")
        self.assertNotContains(r, 'id="jo-sum-followup"')

    def test_owner_next_work_visit_and_materials(self):
        self.sell()
        self.job1.project_manager = self.al
        self.job1.save()
        self.work(self.job1, 4)
        self.order(due=self.today + timedelta(days=2), status="confirmed")
        r = self.page()
        self.assertContains(r, "<b>Al Laborer</b>")
        self.assertContains(r, "Next work visit")
        self.assertContains(r, (self.today + timedelta(days=4)).strftime("%a %b ") + str((self.today + timedelta(days=4)).day))
        self.assertContains(r, 'id="jo-sum-materials"')

    def test_follow_up_owner_is_its_own_line(self):
        js.place_hold(self.job1, "customer", user=self.boss, follow_up_owner=self.office.employee, follow_up_on=self.today + timedelta(days=2))
        r = self.page()
        self.assertContains(r, f'<div id="jo-sum-followup"><dt>Follow-up owner</dt><dd><b>{self.office.employee.name}</b>')
        self.assertContains(r, "<dt>Project manager</dt>")

    def test_materials_hidden_from_a_login_that_cannot_see_them(self):
        self.sell()
        self.order(due=self.today - timedelta(days=3))
        r = self.page(self.sales)
        self.assertNotContains(r, 'id="jo-sum-materials"')
        self.assertEqual(self.item(r, "late_delivery"), "")


class Attention(PageBase):
    def test_nothing_to_do(self):
        r = self.page()
        self.assertContains(r, "Nothing needs attention right now.")

    def test_a_hold_says_how_long_and_offers_the_waiting_status(self):
        js.place_hold(self.job1, "customer", note="Picking a color", user=self.boss)
        js.JobHold.objects.update(started_at=timezone.now() - timedelta(days=19))
        r = self.page()
        it = self.item(r, "hold")
        self.assertIn("Waiting on customer", it)
        self.assertIn("19 days", it)
        self.assertIn("Picking a color", it)
        self.assertIn('href="#jo-hold">Update waiting status', it)
        self.assertContains(r, 'id="jo-hold"')
        self.assertEqual(self.item(self.page(self.sales), "hold").count("Update waiting status"), 0 if not js.may_change(self.sales) else 1)

    def test_several_overdue_deliveries_are_counted_once_each_still_listed(self):
        a = self.order(due=self.today - timedelta(days=2), po="P-1")
        b = self.order(due=self.today - timedelta(days=6), po="P-2")
        r = self.page()
        it = self.item(r, "late_delivery")
        self.assertIn("2 deliveries overdue", it)
        self.assertIn("up to 6 days late", it)
        self.assertIn(reverse("order_page", args=[a.pk]), it)
        self.assertIn(reverse("order_page", args=[b.pk]), it)
        self.assertIn(reverse("material_page", args=[self.job1.pk]), it)       # Open materials
        self.assertEqual(r.content.decode().count('id="jo-att-late_delivery"'), 1)
        self.assertNotIn("not marked delivered", self.item(r, "materials"))     # the same lateness is not said twice

    def test_unscheduled_work_offers_add_a_visit_only_when_allowed(self):
        self.sell()
        r = self.page()
        it = self.item(r, "unscheduled")
        self.assertIn("No work scheduled", it)
        self.assertIn(reverse("admin:core_scheduleentry_add") + f"?job={self.job1.pk}", it)
        self.assertIn("Assign a PM", self.item(r, "unassigned"))
        limited = self.limited_user("view_job", "view_estimate")
        r = self.page(limited)
        self.assertIn("No work scheduled", self.item(r, "unscheduled"))
        self.assertNotIn("Add a visit", self.item(r, "unscheduled"))
        self.assertNotIn("Assign a PM", self.item(r, "unassigned"))
        self.assertNotContains(r, 'id="jo-history"')

    def test_overdue_tasks_and_phases_behind(self):
        Task.objects.create(job=self.job1, title="Order dumpster", due_on=self.today - timedelta(days=1))
        JobPhase.objects.create(job=self.job1, name="Tear-off", start_on=self.today - timedelta(days=5), end_on=self.today - timedelta(days=1), percent=20)
        r = self.page()
        self.assertIn("1 overdue task", self.item(r, "tasks"))
        self.assertIn("Project timeline behind", self.item(r, "phases"))
        self.assertIn(reverse("job_timeline", args=[self.job1.pk]), self.item(r, "phases"))

    def test_a_closed_job_has_nothing_to_chase(self):
        self.job1.stage = self.s["paid"]
        self.job1.save()
        self.order(due=self.today - timedelta(days=2))
        r = self.page()
        self.assertContains(r, "This job is closed.")
        self.assertNotContains(r, 'class="jo-att-item')

    def test_each_warning_shows_once(self):
        js.place_hold(self.job1, "customer", user=self.boss)
        self.order(due=self.today - timedelta(days=2))
        html = self.page().content.decode()
        top = html[:html.index('class="jo-grid"')]                    # the overview above the cards (the Timeline card below is history, not a warning)
        self.assertEqual(top.count("Waiting on customer"), 1)           # the item; "Where this job stands" keeps only the buttons
        self.assertEqual(top.count("deliveries overdue") + top.count("Delivery overdue"), 1)
        self.assertNotIn('class="jo-why"', html)                       # the old list of reasons is gone


class RoofPanel(PageBase):
    def test_a_job_with_no_picture_gets_a_small_empty_state(self):
        r = self.page(self.boss)
        self.assertContains(r, 'id="jo-roof-empty"')
        self.assertContains(r, "No roof picture yet.")
        self.assertContains(r, ">Open roof pins</a>")
