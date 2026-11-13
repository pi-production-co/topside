"""Tests: phase dependencies, dragging, crew, and the customer's timeline link (r172)."""
# ruff: noqa
import json
from datetime import date, timedelta

from django.urls import reverse
from django.utils import timezone

from .. import phases as ph, timeline_share as share
from ..demo import pipeline as demo_pipeline
from ..models import Employee, JobPhase, Job
from .test_phases import PhaseBase

MON = date(2026, 10, 19)


class DependencyTests(PhaseBase):
    def chain(self):
        a = self.phase(name="A", start=MON, end=MON + timedelta(days=1))                  # Mon-Tue
        b = self.phase(name="B", start=MON + timedelta(days=2), end=MON + timedelta(days=3))   # Wed-Thu
        c = self.phase(name="C", start=MON + timedelta(days=4), end=MON + timedelta(days=4))   # Fri
        ph.set_after(b, [a.pk])
        ph.set_after(c, [b.pk])
        return a, b, c

    def test_template_links_each_phase_to_the_one_before_unless_it_overlaps(self):
        made = ph.apply_template(self.job1, self.tpl, MON)
        follows = {p.name: sorted(x.name for x in p.after.all()) for p in made}
        self.assertEqual(follows["Mobilize"], [])
        self.assertEqual(follows["Tear-off"], ["Mobilize"])
        self.assertEqual(follows["Install"], [])                       # lag -1: overlaps the tear-off, so it is free
        self.assertEqual(follows["Inspection"], ["Install"])
        self.assertEqual(follows["Cleanup"], ["Inspection"])

    def test_pushing_the_first_phase_pushes_what_waits_for_it(self):
        a, b, c = self.chain()
        a.end_on = MON + timedelta(days=3)                              # A now runs to Thursday
        a.save()
        self.assertEqual(ph.reflow(self.job1), 2)
        b.refresh_from_db(); c.refresh_from_db()
        self.assertEqual((b.start_on, b.end_on), (MON + timedelta(days=4), MON + timedelta(days=7)))   # Fri to next Mon (2 working days)
        self.assertEqual(c.start_on, MON + timedelta(days=8))                                          # Tuesday

    def test_phases_never_move_earlier_and_finished_ones_stay(self):
        a, b, c = self.chain()
        a.end_on = a.start_on
        a.save()
        self.assertEqual(ph.reflow(self.job1), 0)                      # gap is fine
        b.refresh_from_db()
        self.assertEqual(b.start_on, MON + timedelta(days=2))
        a.end_on = MON + timedelta(days=5)
        a.save()
        JobPhase.objects.filter(pk=b.pk).update(percent=100)
        ph.reflow(self.job1)
        b.refresh_from_db()
        self.assertEqual(b.start_on, MON + timedelta(days=2))          # done: untouched

    def test_waiting_for_two_phases_uses_the_later_end(self):
        a = self.phase(name="A", start=MON, end=MON)
        b = self.phase(name="B", start=MON, end=MON + timedelta(days=2))
        c = self.phase(name="C", start=MON + timedelta(days=1), end=MON + timedelta(days=1))
        ph.set_after(c, [a.pk, b.pk])
        c.refresh_from_db()
        self.assertEqual(c.start_on, MON + timedelta(days=3))

    def test_milestone_keeps_one_day(self):
        a = self.phase(name="A", start=MON, end=MON + timedelta(days=2))
        m = self.phase(name="M", start=MON, end=MON, milestone=True)
        ph.set_after(m, [a.pk])
        m.refresh_from_db()
        self.assertEqual((m.start_on, m.end_on), (MON + timedelta(days=3), MON + timedelta(days=3)))

    def test_no_self_other_job_or_loop(self):
        a, b, c = self.chain()
        with self.assertRaises(ph.PhaseError):
            ph.set_after(a, [a.pk])
        with self.assertRaises(ph.PhaseError):
            ph.set_after(a, [c.pk])                                     # c waits for b waits for a
        other = self.phase(job=self.job2, name="Other", start=MON)
        with self.assertRaises(ph.PhaseError):
            ph.set_after(a, [other.pk])
        ph.set_after(a, ["junk"])                                       # junk ids are ignored
        self.assertEqual(a.after.count(), 0)

    def test_save_phase_and_push_reflow(self):
        a, b, c = self.chain()
        ph.save_phase(a, "A", MON, MON + timedelta(days=5), 0)
        b.refresh_from_db()
        self.assertGreater(b.start_on, MON + timedelta(days=5))
        before = c.start_on
        c.refresh_from_db()
        ph.push(a, 1)
        c.refresh_from_db()
        self.assertGreater(c.start_on, before)

    def test_chart_draws_connectors(self):
        a, b, c = self.chain()
        ch = ph.chart(list(self.job1.phases.prefetch_related("after", "crew")), self.today, extras=True)
        rows = {r["phase"].name: r for r in ch["rows"]}
        self.assertEqual(len(rows["B"]["conn"]), 1)
        self.assertEqual(rows["B"]["conn"][0]["name"], "A")
        self.assertEqual(rows["A"]["conn"], [])
        self.assertFalse(rows["B"]["conn"][0]["bad"])


class MoveTests(PhaseBase):
    def test_move_keeps_length_and_lands_on_workdays(self):
        p = self.phase(name="P", start=MON, end=MON + timedelta(days=2))             # Mon-Wed
        ph.move(p, "move", 4)                                                        # Friday start
        p.refresh_from_db()
        self.assertEqual((p.start_on, p.end_on), (MON + timedelta(days=4), MON + timedelta(days=8)))   # Fri, Mon, Tue
        ph.move(p, "move", 1)                                                        # Saturday -> Monday
        p.refresh_from_db()
        self.assertEqual(p.start_on, MON + timedelta(days=7))
        ph.move(p, "move", -2)                                                       # Saturday back -> Friday
        p.refresh_from_db()
        self.assertEqual(p.start_on.weekday(), 4)

    def test_resize_ends_and_guards(self):
        p = self.phase(name="P", start=MON, end=MON + timedelta(days=2))
        ph.move(p, "end", 2)
        p.refresh_from_db()
        self.assertEqual(p.end_on, MON + timedelta(days=4))
        ph.move(p, "start", 1)
        p.refresh_from_db()
        self.assertEqual(p.start_on, MON + timedelta(days=1))
        with self.assertRaises(ph.PhaseError):
            ph.move(p, "start", 9)
        with self.assertRaises(ph.PhaseError):
            ph.move(p, "end", -9)
        with self.assertRaises(ph.PhaseError):
            ph.move(p, "sideways", 1)
        with self.assertRaises(ph.PhaseError):
            ph.move(p, "move", "x")
        self.assertIs(ph.move(p, "move", 0), p)

    def test_finished_phase_cannot_be_moved_and_milestone_moves(self):
        d = self.phase(name="D", start=MON, end=MON, pct=100)
        with self.assertRaises(ph.PhaseError):
            ph.move(d, "move", 1)
        m = self.phase(name="M", start=MON, end=MON, milestone=True)
        ph.move(m, "end", 2)                                                         # a milestone only ever moves
        m.refresh_from_db()
        self.assertEqual((m.start_on, m.end_on), (MON + timedelta(days=2),) * 2)

    def test_dragging_pushes_followers(self):
        a = self.phase(name="A", start=MON, end=MON + timedelta(days=1))
        b = self.phase(name="B", start=MON + timedelta(days=2), end=MON + timedelta(days=3))
        ph.set_after(b, [a.pk])
        ph.move(a, "end", 3)                                                         # A now ends Friday
        b.refresh_from_db()
        self.assertEqual(b.start_on, MON + timedelta(days=7))                        # B starts the next Monday


class CrewTests(PhaseBase):
    def test_set_crew_only_active_people(self):
        e1 = Employee.objects.create(name="Ann", role="laborer")
        e2 = Employee.objects.create(name="Bob", role="laborer", active=False)
        p = self.phase()
        self.assertEqual(ph.set_crew(p, [e1.pk, e2.pk, "x"]), 1)
        self.assertEqual(list(p.crew.all()), [e1])

    def test_double_booking_is_flagged_across_jobs(self):
        e = Employee.objects.create(name="Ann", role="laborer")
        a = self.phase(job=self.job1, name="Tear-off", start=MON, end=MON + timedelta(days=3))
        b = self.phase(job=self.job2, name="Install", start=MON + timedelta(days=2), end=MON + timedelta(days=5))
        a.crew.add(e); b.crew.add(e)
        got = ph.crew_conflicts(self.job1)
        self.assertEqual(list(got), [a.pk])
        self.assertIn("Ann is also on", got[a.pk][0])
        self.assertIn("Install", got[a.pk][0])
        b.start_on = b.end_on = MON + timedelta(days=10)
        b.save()
        self.assertEqual(ph.crew_conflicts(self.job1), {})
        JobPhase.objects.filter(pk=b.pk).update(start_on=MON, end_on=MON, percent=100)
        self.assertEqual(ph.crew_conflicts(self.job1), {})                          # finished work does not clash

    def test_no_crew_no_queries_needed(self):
        self.phase()
        self.assertEqual(ph.crew_conflicts(self.job1), {})


class ShareDataTests(PhaseBase):
    def test_on_new_off(self):
        self.assertIsNone(share.find("nope"))
        tok = share.turn_on(self.job1)
        self.assertEqual(share.turn_on(self.job1), tok)
        self.assertEqual(share.find(tok).pk, self.job1.pk)
        new = share.new_token(self.job1)
        self.assertNotEqual(new, tok)
        self.assertIsNone(share.find(tok))
        share.turn_off(self.job1)
        self.assertIsNone(share.find(new))
        self.assertEqual(share.public_path(self.job1), "")
        self.assertIsNone(share.find("x" * 80))

    def test_public_view_hides_hidden_phases_and_late_words(self):
        late = self.phase(name="Late one", start=self.today - timedelta(days=9), end=self.today - timedelta(days=5), pct=30)
        self.phase(name="Secret", start=self.today, customer_visible=False)
        v = share.public_view(Job.objects.get(pk=self.job1.pk), self.today)
        self.assertEqual([r["name"] for r in v["rows"]], ["Late one"])
        self.assertEqual(v["rows"][0]["word"], "In progress")
        self.assertNotIn("late", v["rows"][0]["state"])
        self.assertIsNone(share.public_view(self.job2))


class ViewTests(PhaseBase):
    def test_phase_move_endpoint(self):
        p = self.phase(name="P", start=MON, end=MON + timedelta(days=1))
        url = reverse("phase_move", args=[p.pk])
        self.client.force_login(self.dispatch)
        self.assertEqual(self.client.post(url, {"mode": "move", "days": "1"}).status_code, 403)
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.post(url, {"mode": "move", "days": "1"}).status_code, 403)
        self.client.force_login(self.pm_user)
        r = self.client.post(url, {"mode": "move", "days": "2"})
        self.assertEqual(r.json(), {"ok": True})
        p.refresh_from_db()
        self.assertEqual(p.start_on, MON + timedelta(days=2))
        bad = self.client.post(url, {"mode": "end", "days": "-9"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("error", bad.json())
        self.assertEqual(self.client.get(url).status_code, 405)

    def test_edit_form_saves_links_crew_and_visibility(self):
        a = self.phase(name="A", start=MON, end=MON)
        b = self.phase(name="B", start=MON, end=MON)
        e = Employee.objects.create(name="Ann", role="laborer")
        self.client.force_login(self.office)
        self.client.post(reverse("phase_save", args=[b.pk]), {"name": "B", "start_on": MON.isoformat(), "end_on": MON.isoformat(), "percent": "0", "has_extras": "1", "after": [a.pk], "crew": [e.pk]})
        b.refresh_from_db()
        self.assertEqual(list(b.after.all()), [a])
        self.assertEqual(list(b.crew.all()), [e])
        self.assertFalse(b.customer_visible)                                           # box not ticked
        self.assertEqual(b.start_on, MON + timedelta(days=1))                          # moved behind A
        # a loop is refused with a message and nothing else changes
        r = self.client.post(reverse("phase_save", args=[a.pk]), {"name": "A", "start_on": MON.isoformat(), "end_on": MON.isoformat(), "percent": "0", "has_extras": "1", "after": [b.pk], "customer_visible": "1"}, follow=True)
        self.assertContains(r, "cannot wait for each other")
        # a form without the extras leaves them alone
        self.client.post(reverse("phase_save", args=[b.pk]), {"name": "B2", "start_on": b.start_on.isoformat(), "end_on": b.end_on.isoformat(), "percent": "0"})
        b.refresh_from_db()
        self.assertEqual((b.name, b.after.count(), b.crew.count()), ("B2", 1, 1))

    def test_page_offers_drag_to_editors_only_and_shows_lines(self):
        a = self.phase(name="A", start=MON, end=MON)
        b = self.phase(name="B", start=MON + timedelta(days=1), end=MON + timedelta(days=1))
        ph.set_after(b, [a.pk])
        url = reverse("job_timeline", args=[self.job1.pk])
        self.client.force_login(self.office)
        r = self.client.get(url)
        self.assertContains(r, 'data-drag="1"')
        self.assertContains(r, "gt-conn")
        self.assertContains(r, "gt-h r")
        self.client.force_login(self.dispatch)
        r = self.client.get(url)
        self.assertNotContains(r, 'data-drag="1"')
        self.assertNotContains(r, 'id="gt-share"')

    def test_double_booking_shows_on_page(self):
        e = Employee.objects.create(name="Ann", role="laborer")
        a = self.phase(job=self.job1, name="Tear-off", start=MON)
        b = self.phase(job=self.job2, name="Install", start=MON)
        a.crew.add(e); b.crew.add(e)
        self.client.force_login(self.office)
        r = self.client.get(reverse("job_timeline", args=[self.job1.pk]))
        self.assertContains(r, "double-booked")
        self.assertContains(r, "Ann is also on")


class ShareViewTests(PhaseBase):
    def setUp(self):
        super().setUp()
        self.shown = self.phase(name="Tear-off", start=self.today - timedelta(days=8), end=self.today - timedelta(days=4), pct=40, notes="gate code 1234")
        self.hidden = self.phase(name="Internal only", start=self.today, customer_visible=False)
        e = Employee.objects.create(name="Zed Crewman", role="laborer")
        self.shown.crew.add(e)

    def post(self, action, user=None):
        self.client.force_login(user or self.office)
        return self.client.post(reverse("timeline_share", args=[self.job1.pk]), {"action": action})

    def test_office_turns_link_on_replaces_and_off(self):
        self.post("on")
        self.job1.refresh_from_db()
        tok = self.job1.timeline_token
        self.assertTrue(tok)
        page = self.client.get(reverse("job_timeline", args=[self.job1.pk]))
        self.assertContains(page, f"/t/{tok}/")
        self.post("new")
        self.job1.refresh_from_db()
        self.assertNotEqual(self.job1.timeline_token, tok)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("timeline_public", args=[tok])).status_code, 404)
        self.post("off")
        self.job1.refresh_from_db()
        self.assertIsNone(self.job1.timeline_token)

    def test_who_may_turn_it_on(self):
        for u in (self.dispatch, self.sales, self.al_user):
            self.assertEqual(self.post("on", u).status_code, 403)
        self.job1.refresh_from_db()
        self.assertIsNone(self.job1.timeline_token)

    def test_needs_a_visible_phase(self):
        JobPhase.objects.filter(job=self.job1).update(customer_visible=False)
        self.post("on")
        self.job1.refresh_from_db()
        self.assertIsNone(self.job1.timeline_token)

    def test_public_page_content_and_privacy(self):
        tok = share.turn_on(self.job1)
        self.client.logout()
        r = self.client.get(reverse("timeline_public", args=[tok]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Tear-off")
        self.assertContains(r, "In progress")
        self.assertNotContains(r, "Internal only")
        self.assertNotContains(r, "gate code")
        self.assertNotContains(r, "Zed Crewman")
        self.assertNotContains(r, "late")
        self.assertContains(r, 'name="robots" content="noindex')
        self.assertIn("no-store", r["Cache-Control"])
        self.assertEqual(self.client.post(reverse("timeline_public", args=[tok])).status_code, 405)

    def test_gone_when_link_off_unknown_or_nothing_visible(self):
        tok = share.turn_on(self.job1)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("timeline_public", args=["bogus"])).status_code, 404)
        JobPhase.objects.filter(job=self.job1).update(customer_visible=False)
        r = self.client.get(reverse("timeline_public", args=[tok]))
        self.assertContains(r, "isn't available", status_code=404)

    def test_deleting_the_job_removes_phases_and_link(self):
        tok = share.turn_on(self.job1)
        JobPhase.objects.filter(job=self.job1).delete()
        self.client.logout()
        self.assertEqual(self.client.get(reverse("timeline_public", args=[tok])).status_code, 404)


class DemoR172Tests(PhaseBase):
    def test_demo_has_a_link_and_crew(self):
        from ..models import Employee
        Employee.objects.create(name="Crew A", role="crew_lead")
        self.job1.job_type = "commercial"
        self.job1.save()
        JobPhase.objects.all().delete()
        demo_pipeline.add_phases(self.today)
        self.assertTrue(Job.objects.exclude(timeline_token=None).exists())
        self.assertTrue(JobPhase.objects.filter(crew__isnull=False).exists())
        self.assertTrue(JobPhase.after.through.objects.exists())
