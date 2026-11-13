"""Tests: response times (lead to first call, estimate to first follow-up)."""
from datetime import date, timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from .. import leads, logs, response_times as rt
from ..models import Communication, Employee, Estimate, EstimateLine, Prospect, TrackingStart
from .common import DashboardBase

NOW = timezone.now()
RNG = (date.today() - timedelta(days=30), date.today() + timedelta(days=1))


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        self.ann = Employee.objects.create(name="Ann Estimator", role="sales")
        self.bob = Employee.objects.create(name="Bob Estimator", role="sales")
        TrackingStart.objects.update_or_create(name="response_times", defaults={"started_at": NOW - timedelta(days=100)})

    def j(self, rep, name="P"):
        job = self.job("estimate", name=name, address=f"{name} St")
        job.sales_rep = rep
        job.save()
        return job

    def est(self, job, hours_ago, version=1, status="sent", tier="single"):
        sent = NOW - timedelta(hours=hours_ago)
        e = Estimate.objects.create(job=job, version=version, status=status, sent_at=sent, tier=tier)
        EstimateLine.objects.create(estimate=e, description="Roof", quantity=1, unit_price_cents=500000)
        return e

    def touch(self, job, hours_after_sent, sent_hours_ago, channel="call", by_staff=True, direction="out"):
        at = NOW - timedelta(hours=sent_hours_ago) + timedelta(hours=hours_after_sent)
        return Communication.objects.create(job=job, contact=job.primary_contact, channel=channel, direction=direction, body="x", sent_at=at, by_staff=by_staff)


class LeadTests(Base):
    def prospect(self, hours_ago, who=None, name="Lead"):
        p = Prospect.objects.create(name=name, phone="501-555-0100", assigned_to=who)
        Prospect.objects.filter(pk=p.pk).update(created_at=NOW - timedelta(hours=hours_ago))
        return Prospect.objects.get(pk=p.pk)

    def test_first_call_is_stamped_once(self):
        p = self.prospect(5)
        leads.log_call(p, self.boss, "voicemail", now=NOW - timedelta(hours=4))
        first = Prospect.objects.get(pk=p.pk).first_contact_at
        self.assertEqual(first, NOW - timedelta(hours=4))
        leads.log_call(Prospect.objects.get(pk=p.pk), self.boss, "reached", now=NOW)
        self.assertEqual(Prospect.objects.get(pk=p.pk).first_contact_at, first)

    def test_times_per_person_and_waiting_list(self):
        a1, a2, _b1 = self.prospect(48, self.ann, "A1"), self.prospect(48, self.ann, "A2"), self.prospect(10, self.bob, "B1")
        self.prospect(3, None, "Nobody")
        leads.log_call(a1, self.boss, "reached", now=NOW - timedelta(hours=47, minutes=30))     # 30 min
        leads.log_call(a2, self.boss, "reached", now=NOW - timedelta(hours=44))                  # 4 h
        out = rt.leads(*RNG, now=NOW)
        ann = next(r for r in out["reps"] if r["name"] == "Ann Estimator")
        self.assertEqual((ann["n"], ann["contacted"], ann["never"], ann["fast_pct"]), (2, 2, 0, 50))
        self.assertEqual(ann["median_text"], "2 h 15 min")
        self.assertEqual((out["summary"]["n"], out["summary"]["contacted"], out["summary"]["never"]), (4, 2, 2))
        waiting = [w["prospect"].name for w in out["waiting"]]
        self.assertEqual(waiting, ["B1", "Nobody"])                              # oldest first; contacted ones are not waiting
        self.assertEqual(out["waiting"][0]["age"], "10 h")

    def test_leads_outside_the_period_are_left_out(self):
        self.prospect(24 * 90)
        self.assertEqual(rt.leads(*RNG, now=NOW)["summary"]["n"], 0)


class EstimateTests(Base):
    def test_a_proposal_nobody_followed_up_shows_as_never(self):
        self.est(self.j(self.ann), 30)
        out = rt.estimates(*RNG, now=NOW)
        self.assertEqual((out["summary"]["n"], out["summary"]["never"], out["summary"]["followed"]), (1, 1, 0))

    def test_first_human_follow_up_after_the_send_is_timed_per_estimator(self):
        a, b = self.j(self.ann, "A"), self.j(self.bob, "B")
        self.est(a, 50); self.est(b, 50)
        self.touch(a, 6, 50)                                    # Ann: 6 h
        self.touch(a, 30, 50)                                   # a later one does not matter
        self.touch(b, 0.05, 50)                                 # Bob: only the send itself (3 min) - ignored
        out = rt.estimates(*RNG, now=NOW)
        ann = next(r for r in out["reps"] if r["name"] == "Ann Estimator")
        bob = next(r for r in out["reps"] if r["name"] == "Bob Estimator")
        self.assertEqual((ann["followed"], ann["never"], ann["median_text"], ann["fast_pct"]), (1, 0, "6 h", 100))
        self.assertEqual((bob["followed"], bob["never"]), (0, 1))
        self.assertEqual([w["customer"] for w in out["waiting"]], [b.primary_contact.name])

    def test_automatic_messages_and_inbound_contacts_do_not_count(self):
        a = self.j(self.ann)
        self.est(a, 50)
        self.touch(a, 6, 50, channel="sms", by_staff=False)                # automatic text
        self.touch(a, 7, 50, channel="email", by_staff=False)              # automatic email
        self.touch(a, 8, 50, channel="call", by_staff=True, direction="in")  # they called us
        self.touch(a, -60, 50)                                              # before the estimate even went out (start of tracking)
        out = rt.estimates(*RNG, now=NOW)
        self.assertEqual((out["summary"]["followed"], out["summary"]["never"]), (0, 1))

    def test_a_proposal_answered_before_any_follow_up_is_not_blamed(self):
        a = self.j(self.ann)
        e = self.est(a, 50, status="accepted")
        Estimate.objects.filter(pk=e.pk).update(accepted_at=NOW - timedelta(hours=40))
        self.touch(self.j(self.bob, "B"), 1, 80)                           # something logged earlier so tracking has started
        out = rt.estimates(*RNG, now=NOW)
        self.assertEqual((out["summary"]["by_itself"], out["summary"]["never"], out["summary"]["followed"]), (1, 0, 0))

    def test_options_of_one_version_count_once_and_old_or_imported_ones_are_left_out(self):
        a = self.j(self.ann)
        self.est(a, 50, tier="good"); self.est(a, 50, tier="better")          # two options of the same version are one proposal
        self.touch(a, 5, 50)
        out = rt.estimates(*RNG, now=NOW)
        self.assertEqual(out["summary"]["n"], 1)
        imp = self.est(self.j(self.ann, "Imp"), 50)
        Estimate.objects.filter(pk=imp.pk).update(source_ref="QB-1")
        self.assertEqual(rt.estimates(*RNG, now=NOW)["summary"]["n"], 1)

    def test_estimates_sent_before_tracking_started_are_not_counted(self):
        TrackingStart.objects.update(started_at=NOW - timedelta(days=5))
        self.est(self.j(self.ann, "Old"), 24 * 10)
        self.est(self.j(self.ann, "New"), 2)
        self.assertEqual(rt.estimates(*RNG, now=NOW)["summary"]["n"], 1)

    def test_a_follow_up_in_the_app_is_marked_as_by_a_person(self):
        a = self.j(self.ann)
        row = logs.add_entry(self.boss, "call:out", "Spoke with them", job_id=a.pk)
        self.assertTrue(row["obj"].by_staff)
        row = logs.add_entry(self.boss, "sms:out", "Texted", job_id=a.pk)
        self.assertTrue(row["obj"].by_staff)

    def test_a_reminder_by_hand_counts_and_an_automatic_one_does_not(self):
        from .. import followups
        a = self.j(self.ann)
        a.primary_contact.email = "p@example.com"
        a.primary_contact.save()
        e = self.est(a, 24 * 5)
        with mock.patch("core.estimates.email_ready", return_value=True):
            followups.send_reminder(e, self.boss)
        self.assertTrue(Communication.objects.get(body__startswith=followups.PREFIX).by_staff)
        Communication.objects.all().delete()
        with mock.patch("core.estimates.email_ready", return_value=True):
            followups.send_reminder(e, None)
        self.assertFalse(Communication.objects.get(body__startswith=followups.PREFIX).by_staff)


class PageTests(Base):
    def test_page_renders_both_sections_and_the_explainer(self):
        r = self.client.get(reverse("response_times"))
        self.assertContains(r, "rt-leads")
        self.assertContains(r, "rt-nodata")                                  # nothing to measure yet
        a = self.j(self.ann)
        self.est(a, 5)
        self.touch(a, 1, 5)
        r = self.client.get(reverse("response_times"))
        self.assertContains(r, "rt-est-reps")
        self.assertNotContains(r, "rt-nodata")

    def test_page_needs_the_sales_permissions(self):
        self.limited_user("view_invoice")
        self.assertEqual(self.client.get(reverse("response_times")).status_code, 403)

    def test_hours_text(self):
        for mins, text in ((5, "5 min"), (60, "1 h"), (135, "2 h 15 min"), (24 * 60, "1 d"), (26 * 60, "1 d 2 h")):
            self.assertEqual(rt.hours_text(timedelta(minutes=mins)), text)
        self.assertEqual(rt.hours_text(None), "-")
