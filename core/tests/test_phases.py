"""Tests: project phases, templates, the Gantt chart numbers and pages, flags, reports, roles, demo (r171)."""
# ruff: noqa
from datetime import date, timedelta

from django.urls import reverse
from django.utils import timezone

from .. import attention, dashboard as dash, job_status as js, phases as ph, report_builder as rb, roles
from ..demo import pipeline as demo_pipeline
from ..models import JobPhase, PhaseTemplate, PhaseTemplateItem
from .common import PhotoBase


class PhaseBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.mon = self.today - timedelta(days=self.today.weekday())           # this week's Monday
        self.pm_user = self.staffer("pm")
        self.tpl = PhaseTemplate.objects.create(name="Commercial", job_type="commercial")
        for i, (name, days, lag, ms) in enumerate([("Mobilize", 1, 0, False), ("Tear-off", 3, 0, False), ("Install", 4, -1, False), ("Inspection", 1, 0, True), ("Cleanup", 2, 2, False)]):
            PhaseTemplateItem.objects.create(template=self.tpl, name=name, days=days, lag_days=lag, milestone=ms, sort_order=i)

    def phase(self, job=None, name="P", start=None, end=None, pct=0, **kw):
        start = start or self.today
        return JobPhase.objects.create(job=job or self.job1, name=name, start_on=start, end_on=end or start, percent=pct, **kw)


class WorkdayTests(PhaseBase):
    def test_helpers(self):
        fri, mon = date(2026, 10, 23), date(2026, 10, 26)
        self.assertEqual(ph.workday(date(2026, 10, 24)), mon)                  # Saturday moves to Monday
        self.assertEqual(ph.add_workdays(fri, 1), mon)
        self.assertEqual(ph.add_workdays(fri, 5), date(2026, 10, 30))
        self.assertEqual(ph.add_workdays(mon, -1), fri)
        self.assertEqual(ph.add_workdays(mon, 0), mon)
        self.assertEqual(ph.count_workdays(fri, mon), 2)
        self.assertEqual(ph.count_workdays(mon, mon), 1)
        self.assertEqual(ph.count_workdays(mon, fri), -2)


class TemplateTests(PhaseBase):
    def test_layout_skips_weekends_and_overlaps(self):
        made = ph.apply_template(self.job1, self.tpl, date(2026, 10, 23))        # a Friday
        got = [(p.name, p.start_on, p.end_on) for p in made]
        self.assertEqual(got[0], ("Mobilize", date(2026, 10, 23), date(2026, 10, 23)))
        self.assertEqual(got[1], ("Tear-off", date(2026, 10, 26), date(2026, 10, 28)))           # Mon to Wed
        self.assertEqual(got[2], ("Install", date(2026, 10, 28), date(2026, 11, 2)))             # lag -1: starts the day the tear-off ends, 4 working days
        self.assertEqual(got[3][1], got[3][2])
        self.assertTrue(made[3].milestone)
        self.assertEqual(got[3][1], date(2026, 11, 2))                                           # the milestone sits on the end of Install
        self.assertEqual(got[4][1], date(2026, 11, 5))                                           # lag 2: two working days after the milestone, then the day after
        self.assertEqual([p.sort_order for p in made], sorted(p.sort_order for p in made))

    def test_saturday_start_moves_to_monday_and_weekends_can_be_kept(self):
        made = ph.apply_template(self.job1, self.tpl, date(2026, 10, 24))
        self.assertEqual(made[0].start_on, date(2026, 10, 26))
        JobPhase.objects.all().delete()
        made = ph.apply_template(self.job1, self.tpl, date(2026, 10, 24), skip_weekends=False)
        self.assertEqual(made[0].start_on, date(2026, 10, 24))
        self.assertEqual(made[1].end_on, date(2026, 10, 27))

    def test_refusals(self):
        with self.assertRaises(ph.PhaseError):
            ph.apply_template(self.job1, self.tpl, None)
        self.tpl.active = False
        self.tpl.save()
        with self.assertRaises(ph.PhaseError):
            ph.apply_template(self.job1, self.tpl, self.today)
        empty = PhaseTemplate.objects.create(name="Empty")
        with self.assertRaises(ph.PhaseError):
            ph.apply_template(self.job1, empty, self.today)

    def test_editing_a_template_does_not_change_started_timelines(self):
        ph.apply_template(self.job1, self.tpl, self.today)
        PhaseTemplateItem.objects.filter(template=self.tpl).update(name="Renamed")
        self.assertNotIn("Renamed", set(self.job1.phases.values_list("name", flat=True)))


class PhaseChangeTests(PhaseBase):
    def test_add_validations(self):
        with self.assertRaises(ph.PhaseError):
            ph.add_phase(self.job1, "", self.today, self.today)
        with self.assertRaises(ph.PhaseError):
            ph.add_phase(self.job1, "x", self.today, self.today - timedelta(days=1))
        m = ph.add_phase(self.job1, "Inspection", self.today, self.today + timedelta(days=3), milestone=True)
        self.assertEqual(m.end_on, m.start_on)

    def test_percent_stamps_real_dates(self):
        p = self.phase(start=self.today - timedelta(days=2), end=self.today + timedelta(days=2))
        ph.set_percent(p, 40, self.today)
        self.assertEqual((p.actual_start, p.actual_end), (self.today, None))
        ph.set_percent(p, 100, self.today)
        self.assertEqual(p.actual_end, self.today)
        ph.set_percent(p, 60, self.today)
        self.assertIsNone(p.actual_end)
        ph.set_percent(p, 0, self.today)
        self.assertIsNone(p.actual_start)
        for bad in (-1, 101, "x", None):
            with self.assertRaises(ph.PhaseError):
                ph.set_percent(p, bad)

    def test_save_phase(self):
        p = self.phase()
        ph.save_phase(p, "  New   name ", self.today, self.today + timedelta(days=4), "25", " note ")
        p.refresh_from_db()
        self.assertEqual((p.name, p.percent, p.notes), ("New name", 25, "note"))
        with self.assertRaises(ph.PhaseError):
            ph.save_phase(p, "x", self.today, self.today - timedelta(days=1), 0)

    def test_push_moves_this_and_later_unfinished_phases_by_workdays(self):
        a = self.phase(name="A", start=date(2026, 10, 19), end=date(2026, 10, 20), pct=100)
        b = self.phase(name="B", start=date(2026, 10, 21), end=date(2026, 10, 23))
        c = self.phase(name="C", start=date(2026, 10, 26), end=date(2026, 10, 27))
        self.assertEqual(ph.push(b, 2), 2)
        for x in (a, b, c):
            x.refresh_from_db()
        self.assertEqual((a.start_on, b.start_on, b.end_on, c.start_on), (date(2026, 10, 19), date(2026, 10, 23), date(2026, 10, 27), date(2026, 10, 28)))
        ph.push(c, -1)
        c.refresh_from_db()
        self.assertEqual(c.start_on, date(2026, 10, 27))
        with self.assertRaises(ph.PhaseError):
            ph.push(c, 0)


class ChartTests(PhaseBase):
    def test_status_labels(self):
        t = self.today
        self.assertEqual(ph.status(self.phase(pct=100, start=t - timedelta(days=9), end=t - timedelta(days=5)), t), "done")
        self.assertEqual(ph.status(self.phase(start=t - timedelta(days=9), end=t - timedelta(days=5), pct=40), t), "late")
        self.assertEqual(ph.status(self.phase(start=t - timedelta(days=3), end=t + timedelta(days=2), pct=0), t), "behind")
        self.assertEqual(ph.status(self.phase(start=t - timedelta(days=3), end=t + timedelta(days=2), pct=30), t), "active")
        self.assertEqual(ph.status(self.phase(start=t + timedelta(days=3), end=t + timedelta(days=5)), t), "upcoming")
        self.assertEqual(ph.status(self.phase(start=t, end=t + timedelta(days=1)), t), "active")

    def test_chart_numbers_stay_inside_the_chart(self):
        ph.apply_template(self.job1, self.tpl, self.mon)
        c = ph.chart(self.job1.phases.all(), self.today)
        self.assertEqual(len(c["rows"]), 5)
        self.assertEqual(c["start"].weekday(), 0)
        self.assertEqual(c["end"].weekday(), 6)
        for r in c["rows"]:
            self.assertGreaterEqual(r["left"], 0)
            self.assertLessEqual(r["left"] + r["width"], 100.01)
        self.assertTrue(0 <= c["today"] <= 100)
        self.assertEqual(ph.chart([], self.today)["rows"], [])

    def test_weighted_percent_and_actual_bar(self):
        a = self.phase(name="A", start=self.mon, end=self.mon + timedelta(days=3), pct=100)        # 4 days done
        b = self.phase(name="B", start=self.mon + timedelta(days=4), end=self.mon + timedelta(days=5), pct=0)   # 2 days not done
        self.assertEqual(ph.weighted_percent([a, b]), 67)
        a.actual_start = self.mon
        a.actual_end = self.mon + timedelta(days=5)                                                  # ran two days longer than planned
        a.save()
        row = ph.chart([a, b], self.today)["rows"][0]
        self.assertIsNotNone(row["actual"])
        self.assertGreater(row["actual"]["width"], row["width"])

    def test_summary(self):
        self.assertIsNone(ph.summary(self.job1))
        self.phase(name="Done", start=self.today - timedelta(days=9), end=self.today - timedelta(days=6), pct=100)
        self.phase(name="Now", start=self.today - timedelta(days=1), end=self.today + timedelta(days=2), pct=30)
        self.phase(name="Soon", start=self.today + timedelta(days=4), end=self.today + timedelta(days=6))
        s = ph.summary(self.job1)
        self.assertEqual((s["count"], s["done"], s["late"]), (3, 1, 0))
        self.assertEqual([p.name for p in s["now"]], ["Now"])
        self.assertEqual(s["next"].name, "Soon")


class FlagTests(PhaseBase):
    def test_late_phase_flags_the_job_everywhere(self):
        self.phase(name="Membrane", start=self.today - timedelta(days=8), end=self.today - timedelta(days=3), pct=50)
        flags = ph.job_flags(self.job1, self.today)
        self.assertIn('"Membrane" ended 3 days ago and is 50% done', flags[0])
        h = js.health(self.job1, self.today, mat_flags=[])
        self.assertEqual(h["state"], "late")
        self.assertTrue(any("Membrane" in r for r in h["reasons"]))
        keys = {i["key"]: i for i in attention.build_attention(dash.build_dashboard(), urls={"gantt": "/app/gantt/"})}
        self.assertEqual(keys["phases_late"]["count"], 1)

    def test_not_started_on_time_and_finished_phases(self):
        self.phase(name="Late start", start=self.today - timedelta(days=2), end=self.today + timedelta(days=3), pct=0)
        self.assertIn("should have started", ph.job_flags(self.job1, self.today)[0])
        JobPhase.objects.update(percent=100)
        self.assertEqual(ph.job_flags(self.job1, self.today), [])


class PageTests(PhaseBase):
    def test_job_timeline_page_and_edit_forms(self):
        ph.apply_template(self.job1, self.tpl, self.mon)
        self.client.force_login(self.office)
        r = self.client.get(reverse("job_timeline", args=[self.job1.pk]))
        self.assertContains(r, 'id="job-timeline"')
        self.assertContains(r, "Tear-off")
        self.assertContains(r, 'id="gt-edit"')
        self.assertContains(r, "gt-bar")
        self.assertContains(r, "gt-ms")

    def test_empty_job_offers_to_start_one(self):
        self.client.force_login(self.office)
        self.assertContains(self.client.get(reverse("job_timeline", args=[self.job1.pk])), "no timeline yet")
        self.assertContains(self.client.get(reverse("job_overview", args=[self.job1.pk])), "Start a project timeline")

    def test_office_can_start_edit_push_and_remove(self):
        self.client.force_login(self.office)
        r = self.client.post(reverse("phase_template", args=[self.job1.pk]), {"template": self.tpl.pk, "start_on": self.mon.isoformat(), "skip_weekends": "1"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.job1.phases.count(), 5)
        p = self.job1.phases.order_by("sort_order").first()
        self.client.post(reverse("phase_save", args=[p.pk]), {"name": "Mobilize!", "start_on": p.start_on.isoformat(), "end_on": p.end_on.isoformat(), "percent": "100", "notes": ""})
        p.refresh_from_db()
        self.assertEqual((p.name, p.percent), ("Mobilize!", 100))
        before = list(self.job1.phases.exclude(pk=p.pk).order_by("sort_order").values_list("start_on", flat=True))
        q = self.job1.phases.order_by("sort_order")[1]
        self.client.post(reverse("phase_push", args=[q.pk]), {"days": "2"})
        after = list(self.job1.phases.exclude(pk=p.pk).order_by("sort_order").values_list("start_on", flat=True))
        self.assertTrue(all(a > b for a, b in zip(after, before)))
        self.client.post(reverse("phase_add", args=[self.job1.pk]), {"name": "Extra", "start_on": self.mon.isoformat(), "end_on": (self.mon + timedelta(days=1)).isoformat()})
        self.assertTrue(self.job1.phases.filter(name="Extra").exists())
        self.client.post(reverse("phase_delete", args=[p.pk]))
        self.assertFalse(JobPhase.objects.filter(pk=p.pk).exists())

    def test_bad_input_and_unsafe_redirect(self):
        self.client.force_login(self.office)
        r = self.client.post(reverse("phase_add", args=[self.job1.pk]), {"name": "x", "start_on": "nonsense", "next": "https://evil.example/"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith("/app/"))
        self.assertFalse(JobPhase.objects.exists())
        self.client.post(reverse("phase_template", args=[self.job1.pk]), {"template": "9999", "start_on": self.mon.isoformat()})
        self.assertFalse(JobPhase.objects.exists())

    def test_who_may_view_and_edit(self):
        p = self.phase()
        url = reverse("job_timeline", args=[self.job1.pk])
        self.client.force_login(self.dispatch)                                   # may look at jobs, not change them
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'id="gt-edit"')
        self.assertEqual(self.client.post(reverse("phase_add", args=[self.job1.pk]), {"name": "x", "start_on": "2026-11-02", "end_on": "2026-11-03"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("phase_save", args=[p.pk]), {"name": "x", "start_on": "2026-11-02", "end_on": "2026-11-03", "percent": "5"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("phase_push", args=[p.pk]), {"days": "1"}).status_code, 403)
        self.client.force_login(self.al_user)                                    # crew on a visit at this job: view only
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(reverse("phase_delete", args=[p.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("gantt")).status_code, 403)     # the all-jobs page needs job permission
        self.client.force_login(self.cy_user)                                    # crew with no visit on this job: nothing
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.pm_user)                                    # project manager edits but cannot delete
        self.assertEqual(self.client.post(reverse("phase_push", args=[p.pk]), {"days": "1"}).status_code, 302)
        self.assertEqual(self.client.post(reverse("phase_delete", args=[p.pk])).status_code, 403)
        self.assertTrue(JobPhase.objects.filter(pk=p.pk).exists())

    def test_all_jobs_gantt_filters_by_type(self):
        self.job1.job_type = "commercial"
        self.job1.save()
        ph.apply_template(self.job1, self.tpl, self.mon)
        ph.apply_template(self.job2, self.tpl, self.mon)                         # job2 is retail
        self.client.force_login(self.office)
        r = self.client.get(reverse("gantt"))
        self.assertContains(r, f'id="gj-{self.job1.pk}"')
        self.assertNotContains(r, f'id="gj-{self.job2.pk}"')
        self.assertContains(self.client.get(reverse("gantt") + "?type=all"), f'id="gj-{self.job2.pk}"')
        empty = self.client.get(reverse("gantt") + "?type=insurance")
        self.assertContains(empty, "have a project timeline yet")

    def test_job_page_card_summarises(self):
        ph.apply_template(self.job1, self.tpl, self.mon - timedelta(days=14))
        self.client.force_login(self.boss)
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(r, 'id="jo-phases"')
        self.assertContains(r, "Open the Gantt chart")


class RolesReportDemoTests(PhaseBase):
    def test_role_defaults(self):
        roles.ensure_groups()
        has = lambda role, code: ("core", code) in roles.codenames(role)
        for role in ("owner", "office"):
            self.assertTrue(has(role, "delete_jobphase") and has(role, "add_phasetemplate"))
        self.assertTrue(has("pm", "change_jobphase") and not has("pm", "delete_jobphase"))
        for role in ("sales", "dispatcher"):
            self.assertTrue(has(role, "view_jobphase") and not has(role, "add_jobphase"))
        for role in ("crew_lead", "laborer", "warehouse"):
            self.assertFalse(has(role, "view_jobphase"))

    def test_report_builder_phases(self):
        self.phase(name="Late one", start=self.today - timedelta(days=8), end=self.today - timedelta(days=3), pct=20)
        self.phase(name="Fine", start=self.today, end=self.today + timedelta(days=3))
        out = rb.build(rb.clean({"subject": ["phases"], "ff": ["late"], "fo": ["yes"], "fv": [""]}))
        self.assertEqual(out["total"], 1)
        self.client.force_login(self.office)
        self.assertContains(self.client.get(reverse("report_builder") + "?subject=phases"), "Project phases")
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("report_builder") + "?subject=phases").status_code, 403)

    def test_phase_template_admin_page(self):
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("admin:core_phasetemplate_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:core_phasetemplate_change", args=[self.tpl.pk])).status_code, 200)

    def test_demo_timelines_added_once(self):
        n = demo_pipeline.add_phases()
        self.assertGreaterEqual(n, 8)
        self.assertEqual(demo_pipeline.add_phases(), n)
        self.assertTrue(ph.attention_counts()[0] >= 1)                           # the demo has one running late
