"""Tests: waiting-on status, job health, progress, timeline, the Stuck and waiting page, board badges, report fields, demo data (r168)."""
# ruff: noqa
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from .. import attention, dashboard as dash, job_status as js, pipeline, report_builder as rb
from ..demo import pipeline as demo_pipeline
from ..models import Job, JobHold, JobStageHistory, MaterialOrder, ScheduleEntry, Supplier, Task
from .common import PhotoBase


class StatusBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        ScheduleEntry.objects.all().delete()          # the shared fixtures book an install, which would (rightly) flag "no materials ordered"

    def age_stage(self, job, days):
        """Pretend the job entered its current stage `days` ago."""
        JobStageHistory.objects.filter(job=job).delete()
        h = JobStageHistory.objects.create(job=job, to_stage=job.stage)
        JobStageHistory.objects.filter(pk=h.pk).update(changed_at=timezone.now() - timedelta(days=days))


class HoldTests(StatusBase):
    def test_place_update_and_clear(self):
        h = js.place_hold(self.job1, "permit", "  City   review ", self.today + timedelta(days=3), self.boss)
        self.assertEqual(h.note, "City review")
        self.assertEqual(js.active_hold(self.job1), h)
        again = js.place_hold(self.job1, "insurance", "Adjuster", None, self.boss)
        self.assertEqual(again.pk, h.pk)                                   # updated, not a second open hold
        self.assertEqual(JobHold.objects.filter(job=self.job1).count(), 1)
        self.assertEqual(JobHold.objects.get().reason, "insurance")
        js.clear_hold(self.job1, self.boss)
        self.assertIsNone(js.active_hold(self.job1))
        with self.assertRaises(js.HoldError):
            js.clear_hold(self.job1, self.boss)
        js.place_hold(self.job1, "weather", "", None, self.boss)           # a new one after clearing
        self.assertEqual(JobHold.objects.filter(job=self.job1).count(), 2)

    def test_bad_reason_and_bad_date(self):
        with self.assertRaises(js.HoldError):
            js.place_hold(self.job1, "nonsense")
        with self.assertRaises(js.HoldError):
            js.parse_date("13/45/2026")
        self.assertIsNone(js.parse_date(""))

    def test_late_and_forgotten(self):
        h = js.place_hold(self.job1, "permit", "", self.today - timedelta(days=1))
        self.assertTrue(js.hold_view(h)["late"])
        h.expected_on = None
        h.started_at = timezone.now() - timedelta(days=js.LONG_HOLD_DAYS + 1)
        h.save()
        self.assertTrue(js.hold_view(h)["forgotten"])
        self.assertFalse(js.hold_view(h)["late"])


class FollowUpTests(StatusBase):
    def test_set_update_reassign(self):
        h = js.place_hold(self.job1, "insurance", "Adjuster", self.today + timedelta(days=10), self.boss, follow_up_owner=self.al, follow_up_on=self.today + timedelta(days=2))
        t = h.follow_up_task
        self.assertIsNotNone(t)
        self.assertEqual((t.assigned_to, t.due_on, t.job, t.done_at), (self.al, self.today + timedelta(days=2), self.job1, None))
        rows = js.follow_ups_for(self.al)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["job_id"], self.job1.pk)
        self.assertFalse(rows[0]["late"])

        again = js.place_hold(self.job1, "insurance", "Adjuster", self.today + timedelta(days=10), self.boss, follow_up_owner=self.bo, follow_up_on=self.today + timedelta(days=5))
        self.assertEqual(again.follow_up_task_id, t.pk)             # same task, reassigned rather than duplicated
        t.refresh_from_db()
        self.assertEqual((t.assigned_to, t.due_on), (self.bo, self.today + timedelta(days=5)))
        self.assertEqual(js.follow_ups_for(self.al), [])
        self.assertEqual(len(js.follow_ups_for(self.bo)), 1)

    def test_finishing_the_task_leaves_the_hold_open(self):
        from .. import tasks as tasks_mod
        h = js.place_hold(self.job1, "materials", "", None, self.boss, follow_up_owner=self.al, follow_up_on=self.today)
        tasks_mod.set_done(h.follow_up_task, self.boss)
        self.assertIsNotNone(js.active_hold(self.job1))             # the hold is untouched
        self.assertEqual(js.follow_ups_for(self.al), [])             # but it drops off the open follow-up list

    def test_clearing_the_hold_closes_the_task_but_keeps_it(self):
        h = js.place_hold(self.job1, "materials", "", None, self.boss, follow_up_owner=self.al, follow_up_on=self.today)
        t = h.follow_up_task
        js.clear_hold(self.job1, self.boss)
        t.refresh_from_db()
        self.assertIsNotNone(t.done_at)
        self.assertEqual(Task.objects.filter(pk=t.pk).count(), 1)
        self.assertEqual(js.follow_ups_for(self.al), [])

    def test_a_later_hold_gets_its_own_follow_up(self):
        h1 = js.place_hold(self.job1, "materials", "", None, self.boss, follow_up_owner=self.al, follow_up_on=self.today)
        js.clear_hold(self.job1, self.boss)
        h2 = js.place_hold(self.job1, "weather", "", None, self.boss, follow_up_owner=self.al, follow_up_on=self.today + timedelta(days=1))
        self.assertNotEqual(h1.follow_up_task_id, h2.follow_up_task_id)
        self.assertEqual(Task.objects.filter(job=self.job1).count(), 2)

    def test_blank_follow_up_fields_create_no_task(self):
        h = js.place_hold(self.job1, "permit", "", self.today + timedelta(days=3), self.boss)
        self.assertIsNone(h.follow_up_task)
        self.assertEqual(Task.objects.count(), 0)

    def test_overdue_follow_up_flagged(self):
        h = js.place_hold(self.job1, "materials", "", None, self.boss, follow_up_owner=self.al, follow_up_on=self.today - timedelta(days=1))
        self.assertTrue(js.hold_view(h)["follow_up_late"])
        self.assertTrue(js.follow_ups_for(self.al)[0]["late"])

    def test_owner_picker_is_limited_to_employees_who_can_view_jobs(self):
        names = {e.name for e in js.followup_owner_choices()}
        self.assertIn(self.office.employee.name, names)                 # office role: has core.view_job
        self.assertNotIn(self.al.name, names)                            # laborer role: My day only, no job permission

    def test_hold_form_only_offers_eligible_owners(self):
        # Al Laborer legitimately appears elsewhere on the page (the Tasks card's assignee picker is unrestricted),
        # so check the follow-up owner <select> specifically rather than the whole page.
        self.client.force_login(self.office)
        page = self.client.get(reverse("job_overview", args=[self.job1.pk])).content.decode()
        start = page.index('name="follow_up_owner"')
        owner_options = page[start:page.index("</select>", start)]
        self.assertIn(self.office.employee.name, owner_options)
        self.assertNotIn(self.al.name, owner_options)


class HealthTests(StatusBase):
    def test_ok_stalled_waiting_late(self):
        self.age_stage(self.job1, 2)
        self.assertEqual(js.health(self.job1)["state"], "ok")
        self.age_stage(self.job1, js.STALE_DAYS + 1)
        self.assertEqual(js.health(self.job1)["state"], "stalled")
        js.place_hold(self.job1, "customer", "Signature", self.today + timedelta(days=5))
        got = js.health(self.job1)
        self.assertEqual(got["state"], "waiting")                          # waiting explains the age, so it is not "stuck"
        self.assertIn("Waiting on customer", got["reasons"][0])
        h = js.active_hold(self.job1)
        h.expected_on = self.today - timedelta(days=2)
        h.save()
        self.assertEqual(js.health(self.job1)["state"], "late")

    def test_overdue_task_and_late_delivery_make_it_late(self):
        self.age_stage(self.job1, 1)
        Task.objects.create(title="Late one", job=self.job1, due_on=self.today - timedelta(days=1))
        got = js.health(self.job1)
        self.assertEqual(got["state"], "late")
        self.assertIn("1 overdue task", got["reasons"][0])
        Task.objects.all().delete()
        sup = Supplier.objects.create(name="ABC")
        MaterialOrder.objects.create(job=self.job1, supplier=sup, status="placed", delivery_date=self.today - timedelta(days=2))
        self.assertIn("not marked delivered", js.health(self.job1)["reasons"][0])
        MaterialOrder.objects.update(status="delivered")
        self.assertEqual(js.health(self.job1)["state"], "ok")

    def test_closed_jobs_are_never_flagged(self):
        job = self.job("paid", name="Done Folk", address="9 Done St")
        self.age_stage(job, 90)
        self.assertEqual(js.health(job)["state"], "closed")


class ProgressTests(StatusBase):
    def test_task_progress_and_stage_position(self):
        self.assertIsNone(js.task_progress(self.job1)["pct"])
        done = Task.objects.create(title="a", job=self.job1, done_at=timezone.now())
        Task.objects.create(title="b", job=self.job1)
        self.assertEqual(js.task_progress(self.job1), {"total": 2, "done": 1, "pct": 50})
        pos, count = js.stage_position(self.job1)
        self.assertTrue(1 <= pos <= count)


class TimelineTests(StatusBase):
    def test_timeline_has_everything_in_date_order(self):
        sup = Supplier.objects.create(name="ABC")
        MaterialOrder.objects.create(job=self.job1, supplier=sup, status="placed", placed_at=timezone.now(), delivery_date=self.today + timedelta(days=4))
        Task.objects.create(title="Pull permit", job=self.job1, due_on=self.today + timedelta(days=1))
        Task.objects.create(title="Called", job=self.job1, done_at=timezone.now())
        js.place_hold(self.job1, "permit", "City", self.today + timedelta(days=6))
        ev = js.timeline(self.job1)
        text = " | ".join(e["text"] for e in ev)
        for bit in ("Job created", "Ordered from ABC", "Delivery from ABC (expected)", "Due: Pull permit", "Done: Called", "Waiting on permit", "Expected to clear"):
            self.assertIn(bit, text)
        days = [e["day"] for e in ev]
        self.assertEqual(days, sorted(days))
        self.assertEqual(next(e for e in ev if e["text"] == "Due: Pull permit")["state"], "ahead")

    def test_overdue_and_cancelled_visits_are_marked(self):
        Task.objects.create(title="Old", job=self.job1, due_on=self.today - timedelta(days=3))
        ev = js.timeline(self.job1)
        self.assertEqual(next(e for e in ev if e["text"] == "Due: Old")["state"], "late")


class PageTests(StatusBase):
    def test_job_page_shows_status_and_timeline(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(r, 'id="jo-status"')
        self.assertContains(r, 'id="jo-timeline"')
        self.assertContains(r, "Mark as waiting on something")

    def test_office_sets_and_clears_a_hold_from_the_job_page(self):
        self.client.force_login(self.office)
        url = reverse("job_hold_set", args=[self.job1.pk])
        r = self.client.post(url, {"reason": "insurance", "note": "State Farm check", "expected_on": (self.today + timedelta(days=4)).isoformat()})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(JobHold.objects.get().note, "State Farm check")
        page = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(page, "<b>Waiting on insurance</b>")          # r374: said once, under Needs attention, with the note
        self.assertContains(page, "State Farm check")
        self.assertContains(page, "jo-hold-clear")
        self.client.post(reverse("job_hold_clear", args=[self.job1.pk]))
        self.assertIsNotNone(JobHold.objects.get().cleared_at)

    def test_follow_up_owner_and_date_from_the_hold_form(self):
        self.client.force_login(self.office)
        owner = self.office.employee
        url = reverse("job_hold_set", args=[self.job1.pk])
        r = self.client.post(url, {"reason": "insurance", "note": "State Farm check", "follow_up_owner": str(owner.pk),
                                    "follow_up_on": (self.today - timedelta(days=1)).isoformat()})
        self.assertEqual(r.status_code, 302)
        hold = JobHold.objects.get()
        self.assertEqual((hold.follow_up_owner, hold.follow_up_on), (owner, self.today - timedelta(days=1)))
        page = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(page, f'<div id="jo-sum-followup"><dt>Follow-up owner</dt><dd><b>{owner.name}</b>')     # r374: the production summary
        self.assertContains(page, f"Follow-up: {owner.name}, overdue")                                                 # and the hold under Needs attention
        self.assertContains(page, "overdue")
        self.client.post(reverse("job_hold_clear", args=[self.job1.pk]))
        hold.follow_up_task.refresh_from_db()
        self.assertIsNotNone(hold.follow_up_task.done_at)

    def test_follow_up_owner_outside_the_eligible_list_is_dropped(self):
        # A hand-edited form or stale page could still post a laborer's id directly: the view re-checks against
        # the same eligible list the <select> offers, same as r357's picker restriction, rather than trusting it.
        self.client.force_login(self.office)
        url = reverse("job_hold_set", args=[self.job1.pk])
        r = self.client.post(url, {"reason": "insurance", "follow_up_owner": str(self.al.pk), "follow_up_on": self.today.isoformat()})
        self.assertEqual(r.status_code, 302)
        hold = JobHold.objects.get()
        self.assertIsNone(hold.follow_up_owner)
        self.assertIsNone(hold.follow_up_task)

    def test_bad_input_changes_nothing_and_next_is_safe(self):
        self.client.force_login(self.office)
        r = self.client.post(reverse("job_hold_set", args=[self.job1.pk]), {"reason": "bogus"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(JobHold.objects.exists())
        r = self.client.post(reverse("job_hold_set", args=[self.job1.pk]), {"reason": "permit", "next": "https://evil.example/"})
        self.assertTrue(r["Location"].startswith("/app/"))

    def test_people_who_may_not_change_jobs_cannot_set_holds_and_see_no_form(self):
        self.client.force_login(self.dispatch)                              # may view jobs, not change them
        self.assertEqual(self.client.post(reverse("job_hold_set", args=[self.job1.pk]), {"reason": "permit"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("job_hold_clear", args=[self.job1.pk])).status_code, 403)
        page = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(page, 'id="jo-status"')
        self.assertNotContains(page, "Mark as waiting on something")
        self.client.force_login(self.al_user)                               # crew: no job permissions at all
        self.assertEqual(self.client.post(reverse("job_hold_set", args=[self.job1.pk]), {"reason": "permit"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("stuck_jobs")).status_code, 403)
        self.assertFalse(JobHold.objects.exists())

    def test_stuck_page_groups_jobs(self):
        self.age_stage(self.job1, js.STALE_DAYS + 3)
        js.place_hold(self.job2, "materials", "Backordered", self.today - timedelta(days=1))
        self.client.force_login(self.boss)
        r = self.client.get(reverse("stuck_jobs"))
        self.assertContains(r, 'id="sj-waiting"')
        self.assertContains(r, 'id="sj-stalled"')
        self.assertContains(r, "Backordered")
        self.assertContains(r, self.job1.primary_contact.name)

    def test_stuck_page_all_clear(self):
        JobStageHistory.objects.all().delete()
        self.client.force_login(self.boss)
        for j in Job.objects.all():
            JobStageHistory.objects.create(job=j, to_stage=j.stage)
        self.assertContains(self.client.get(reverse("stuck_jobs")), "All clear")


class BoardTests(StatusBase):
    def test_held_cards_show_the_badge_and_are_not_counted_stale(self):
        self.age_stage(self.job1, js.STALE_DAYS + 5)
        before = pipeline.build_pipeline(today=self.today)
        js.place_hold(self.job1, "permit", "City review")
        after = pipeline.build_pipeline(today=self.today)
        self.assertEqual(after.stale_count, before.stale_count - 1)
        self.assertEqual(after.held_count, 1)
        self.client.force_login(self.boss)
        r = self.client.get(reverse("pipeline_board"))
        self.assertContains(r, "Waiting on permit or inspection: City review")
        self.assertContains(r, "waiting on something")

    def test_task_progress_on_the_card_and_panel(self):
        Task.objects.create(title="a", job=self.job1, done_at=timezone.now())
        Task.objects.create(title="b", job=self.job1, due_on=self.today - timedelta(days=1))
        js.place_hold(self.job1, "customer", "Deposit")
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("pipeline_board")), "1 of 2 tasks done")
        d = self.client.get(reverse("pipeline_job_detail", args=[self.job1.pk])).json()
        self.assertEqual((d["tasks_total"], d["tasks_done"], d["late_tasks"]), (2, 1, 1))
        self.assertIn("Deposit", d["hold"]["text"])


class AttentionAndReportTests(StatusBase):
    def test_dashboard_attention_lists_late_holds_only(self):
        js.place_hold(self.job1, "permit", "", self.today + timedelta(days=3))
        d = dash.build_dashboard()
        self.assertFalse([i for i in attention.build_attention(d) if i["key"] == "holds_late"])
        js.place_hold(self.job1, "permit", "", self.today - timedelta(days=1))
        items = [i for i in attention.build_attention(dash.build_dashboard()) if i["key"] == "holds_late"]
        self.assertEqual(items[0]["count"], 1)

    def test_report_builder_can_list_waiting_jobs(self):
        js.place_hold(self.job1, "insurance", "Check", self.today + timedelta(days=2))
        conf = rb.clean({"subject": ["jobs"], "ff": ["waiting"], "fo": ["yes"], "fv": [""]})
        self.assertEqual(len(rb.build(conf)["rows"]), 1)
        conf = rb.clean({"subject": ["jobs"], "group": ["waiting_for"]})
        self.assertIn("Insurance", str(rb.build(conf)))
        self.assertTrue([p for p in rb.PRESETS if p[0] == "Jobs waiting on something"])


class DemoTests(StatusBase):
    def test_demo_holds_are_added_once(self):
        n = demo_pipeline.add_holds()
        self.assertGreaterEqual(n, 1)
        self.assertEqual(demo_pipeline.add_holds(), n)


class DeleteJobTests(StatusBase):
    """Deleting a job that has estimates/invoices must work for real (the activity log used to point at the job being deleted)."""

    def test_deleting_a_job_with_an_estimate_and_invoice_through_the_list_action(self):
        from decimal import Decimal
        from ..models import ChangeLog, Estimate, EstimateLine, Invoice
        est = Estimate.objects.create(job=self.job1, version=1, tax_rate=Decimal("0.05"))
        EstimateLine.objects.create(estimate=est, description="Shingles", quantity=Decimal("2"), unit_price_cents=10000)
        Invoice.objects.create(job=self.job1)
        js.place_hold(self.job1, "permit", "x")
        Task.objects.create(title="t", job=self.job1)
        pk = self.job1.pk
        self.client.force_login(self.boss)
        url = reverse("admin:core_job_changelist")
        self.assertEqual(self.client.post(url, {"action": "delete_selected", "_selected_action": [pk]}).status_code, 200)
        r = self.client.post(url, {"action": "delete_selected", "_selected_action": [pk], "post": "yes"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Job.objects.filter(pk=pk).exists())
        self.assertTrue(ChangeLog.objects.filter(model="job", object_id=pk, action="deleted").exists())      # the history of what was deleted is kept
        self.assertFalse(ChangeLog.objects.filter(job_id=pk).exists())

    def test_deleting_one_invoice_still_links_the_log_to_its_job(self):
        from ..models import ChangeLog, Invoice
        inv = Invoice.objects.create(job=self.job1)
        self.client.force_login(self.boss)
        self.client.post(reverse("admin:core_invoice_delete", args=[inv.pk]), {"post": "yes"})
        self.assertTrue(ChangeLog.objects.filter(model="invoice", action="deleted", job=self.job1).exists())
