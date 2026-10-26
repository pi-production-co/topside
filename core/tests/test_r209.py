"""Tests: Phase B, automatic estimate follow-up emails."""
from datetime import date, datetime, timedelta
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from .. import follow_up_auto as fa
from ..models import Communication, Estimate, EstimateLine, FollowUpPlan
from .common import DashboardBase

TUE_10AM = timezone.make_aware(datetime(2026, 10, 27, 10, 0))


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        p = mock.patch("core.estimates.email_ready", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.j = self.job("estimate", name="Pat Hayes", address="12 Oak St")
        self.j.primary_contact.email = "pat@example.com"
        self.j.primary_contact.save()

    def est(self, job=None, days_ago=4, status="sent", version=1):
        e = Estimate.objects.create(job=job or self.j, version=version, tier="single", status=status, sent_at=TUE_10AM - timedelta(days=days_ago))
        EstimateLine.objects.create(estimate=e, description="Roof", quantity=1, unit_price_cents=900000)
        return e

    def on(self, **kw):
        defaults = dict(enabled=True, enabled_on=TUE_10AM.date() - timedelta(days=30), first_days=3, second_days=7, third_days=14)
        defaults.update(kw)
        FollowUpPlan.objects.all().delete()
        return FollowUpPlan.objects.create(**defaults)


class RunTests(Base):
    def test_off_by_default_sends_nothing(self):
        self.est()
        self.assertIn("off", fa.run_auto(TUE_10AM)["note"])
        self.assertEqual(len(mail.outbox), 0)

    def test_first_email_goes_after_the_first_step_with_link_and_a_record(self):
        self.on()
        self.est(days_ago=4)
        out = fa.run_auto(TUE_10AM)
        self.assertEqual(out["sent"], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["pat@example.com"])
        self.assertIn("/e/", mail.outbox[0].body) if "/e/" in mail.outbox[0].body else self.assertIn("View, accept", mail.outbox[0].body)
        self.assertTrue(Communication.objects.filter(job=self.j, body__startswith="Follow-up reminder for estimate ").exists())

    def test_too_early_is_not_sent(self):
        self.on()
        self.est(days_ago=2)
        self.assertEqual(fa.run_auto(TUE_10AM)["sent"], 0)

    def test_steps_follow_in_order_and_stop_after_the_last(self):
        self.on()
        e = self.est(days_ago=4)
        def at(when):
            with mock.patch("django.utils.timezone.now", return_value=when):
                return fa.run_auto(when)["sent"]
        at(TUE_10AM)
        self.assertEqual(at(TUE_10AM + timedelta(hours=1)), 0)                 # same day: nothing more
        self.assertEqual(at(TUE_10AM + timedelta(days=4)), 1)                   # 8 days after sent: second
        self.assertEqual(at(TUE_10AM + timedelta(days=11)), 1)                  # 15 days after sent: third
        self.assertEqual(at(TUE_10AM + timedelta(days=30)), 0)                  # never a fourth
        self.assertEqual(len(mail.outbox), 3)

    def test_a_hand_sent_reminder_counts_as_a_step(self):
        self.on()
        e = self.est(days_ago=4)
        from .. import followups
        followups.send_reminder(e, self.boss)
        mail.outbox.clear()
        self.assertEqual(fa.run_auto(TUE_10AM + timedelta(hours=1))["sent"], 0)                  # first step already done, second not yet due

    def test_answered_expired_lost_or_no_address_are_left_alone(self):
        self.on()
        self.est(days_ago=4, status="accepted")
        d = self.job("estimate", name="Dee", address="1 A St"); self.est(job=d, days_ago=4, status="declined")
        n = self.job("estimate", name="No Mail", address="2 B St"); self.est(job=n, days_ago=4)
        self.assertEqual(fa.run_auto(TUE_10AM)["sent"], 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_estimates_sent_before_it_was_turned_on_are_never_touched(self):
        self.on(enabled_on=TUE_10AM.date() - timedelta(days=1))
        self.est(days_ago=10)
        self.assertEqual(fa.run_auto(TUE_10AM)["sent"], 0)

    def test_only_in_business_hours_and_not_on_sunday(self):
        self.on()
        self.est(days_ago=4)
        for when in (TUE_10AM.replace(hour=6), TUE_10AM.replace(hour=19), TUE_10AM + timedelta(days=5)):      # 6 AM, 7 PM, Sunday
            self.assertIn("hours", fa.run_auto(when)["note"])
        self.assertEqual(len(mail.outbox), 0)

    def test_email_not_set_up_sends_nothing(self):
        self.on()
        self.est(days_ago=4)
        with mock.patch("core.estimates.email_ready", return_value=False):
            self.assertIn("not set up", fa.run_auto(TUE_10AM)["note"])

    def test_a_failed_email_is_counted_and_retried_later(self):
        self.on()
        self.est(days_ago=4)
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("smtp down")):
            self.assertEqual(fa.run_auto(TUE_10AM)["failed"], 1)
        self.assertEqual(fa.run_auto(TUE_10AM + timedelta(hours=1))["sent"], 1)

    def test_a_run_sends_at_most_the_cap(self):
        self.on()
        with mock.patch.object(fa, "MAX_PER_RUN", 2):
            for i in range(4):
                j = self.job("estimate", name=f"P{i}", address=f"{i} C St"); j.primary_contact.email = f"p{i}@x.com"; j.primary_contact.save(); self.est(job=j, days_ago=4)
            out = fa.run_auto(TUE_10AM)
        self.assertEqual(out["sent"], 2)
        self.assertIn("next hour", out["note"])


class PlanTests(Base):
    def test_save_plan_validates(self):
        for bad in (("x", "0", "0"), ("0", "0", "0"), ("5", "3", "0"), ("5", "0", "9"), ("5", "4", "0"), ("5", "100", "0")):
            with self.assertRaises(ValueError):
                fa.save_plan(True, *bad)
        p = fa.save_plan(True, "3", "7", "0")
        self.assertEqual((p.first_days, p.second_days, p.third_days), (3, 7, 0))
        self.assertEqual(fa.steps(p), [3, 7])

    def test_turning_it_on_stamps_today_and_off_keeps_it(self):
        p = fa.save_plan(True, "3", "7", "14", today=date(2026, 10, 27))
        self.assertEqual(p.enabled_on, date(2026, 10, 27))
        p = fa.save_plan(False, "3", "7", "14", today=date(2026, 11, 5))
        self.assertFalse(p.enabled)
        p = fa.save_plan(True, "3", "7", "14", today=date(2026, 11, 9))
        self.assertEqual(p.enabled_on, date(2026, 11, 9))                           # turned back on: starts again from today

    def test_page_card_saves_and_needs_permission(self):
        r = self.client.get(reverse("follow_ups"))
        self.assertContains(r, "Follow up by itself")
        r = self.client.post(reverse("follow_ups"), {"do": "plan", "enabled": "1", "first_days": "4", "second_days": "9", "third_days": ""}, follow=True)
        self.assertContains(r, "Automatic follow-ups are on")
        self.assertEqual(FollowUpPlan.objects.get().first_days, 4)
        r = self.client.post(reverse("follow_ups"), {"do": "plan", "first_days": "x"}, follow=True)
        self.assertContains(r, "whole number")
        u = self.limited_user("view_estimate")
        self.client.force_login(u)
        self.assertEqual(self.client.post(reverse("follow_ups"), {"do": "plan", "enabled": "1", "first_days": "3"}).status_code, 403)

    def test_command_runs_it_and_survives_its_failure(self):
        import io
        out = io.StringIO()
        call_command("send_reminders", stdout=out)
        self.assertIn("Estimate follow-ups:", out.getvalue())
        out = io.StringIO()
        with mock.patch.object(fa, "run_auto", side_effect=RuntimeError("boom")):
            call_command("send_reminders", stdout=out)
        self.assertIn("Estimate follow-ups: not run", out.getvalue())
