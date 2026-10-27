"""Tests: automatic emails to new leads (core/lead_sequence.py, core/sequence_views.py)."""
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import lead_sequence as ls, leads
from ..models import BrandSettings, LeadSequence, Prospect, SequenceSend
from .common import DashboardBase

TZ = ZoneInfo(timezone.get_current_timezone_name())
WEEKDAY_10AM = datetime(2026, 10, 28, 10, 0, tzinfo=TZ)         # a Wednesday


@override_settings(PUBLIC_URL="https://app.example.com")
class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        b = BrandSettings.objects.first() or BrandSettings.objects.create()
        b.company_name, b.company_address, b.company_phone, b.company_email = "Acme Roofing", "1 Main St, Little Rock, AR", "(501) 555-0100", "office@acme.test"
        b.save()
        p = mock.patch("core.estimates.email_ready", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.seq = ls.current()
        self.seq.enabled, self.seq.enabled_on = True, WEEKDAY_10AM.date() - timedelta(days=30)
        self.seq.save()

    def lead(self, name="Sam Rivera", email="sam@example.com", days_old=0, **kw):
        p = Prospect.objects.create(name=name, email=email, phone="(501) 555-0101", **kw)
        Prospect.objects.filter(pk=p.pk).update(created_at=WEEKDAY_10AM - timedelta(days=days_old))
        p.refresh_from_db()
        return p

    def go(self, at=WEEKDAY_10AM):
        return ls.run_auto(at)


class SendingTests(Base):
    def test_first_email_goes_right_away_with_footer(self):
        p = self.lead()
        out = self.go()
        self.assertEqual(out["sent"], 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ["sam@example.com"])
        self.assertIn("Hi Sam,", m.body)
        self.assertIn("Acme Roofing", m.body)
        self.assertIn("1 Main St, Little Rock, AR", m.body)
        self.assertIn("https://app.example.com/unsubscribe/", m.body)
        self.assertIn("List-Unsubscribe", m.extra_headers)
        self.assertEqual(m.reply_to, ["office@acme.test"])
        p.refresh_from_db()
        self.assertIn("automatic email 1 sent", p.notes)
        self.assertEqual(SequenceSend.objects.get().step_number, 1)

    def test_never_twice_and_next_waits_for_its_day(self):
        self.lead()
        self.go()
        self.assertEqual(self.go()["sent"], 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_later_steps_follow_in_order(self):
        self.lead(days_old=4)
        self.assertEqual(self.go()["sent"], 1)                 # email 1 (day 0)
        self.assertEqual(self.go()["sent"], 0)                 # a day apart
        later = WEEKDAY_10AM + timedelta(days=1, hours=1)
        self.assertEqual(ls.run_auto(later)["sent"], 1)         # email 2 (day 3)
        self.assertEqual(SequenceSend.objects.count(), 2)

    def test_off_means_off_and_old_prospects_untouched(self):
        self.seq.enabled = False
        self.seq.save()
        self.lead()
        self.assertEqual(self.go()["sent"], 0)
        Prospect.objects.all().delete()
        self.seq.enabled = True
        self.seq.enabled_on = WEEKDAY_10AM.date()
        self.seq.save()
        self.lead("Old", "old@example.com", days_old=3)
        self.assertEqual(self.go()["sent"], 0)

    def test_sending_hours_and_sunday(self):
        self.lead()
        self.assertEqual(self.go(WEEKDAY_10AM.replace(hour=22))["note"], "Outside sending hours.")
        self.assertEqual(self.go(WEEKDAY_10AM + timedelta(days=4))["note"], "Outside sending hours.")     # Sunday
        self.assertFalse(mail.outbox)

    def test_email_not_set_up(self):
        with mock.patch("core.estimates.email_ready", return_value=False):
            self.lead()
            self.assertEqual(self.go()["note"], "Email is not set up.")

    def test_cap_per_run(self):
        for i in range(ls.MAX_PER_RUN + 3):
            self.lead(f"P{i}", f"p{i}@example.com")
        self.assertEqual(self.go()["sent"], ls.MAX_PER_RUN)
        self.assertEqual(self.go()["sent"], 3)

    def test_failure_is_counted_and_retried(self):
        self.lead()
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("down")):
            out = self.go()
        self.assertEqual((out["sent"], out["failed"]), (0, 1))
        self.assertEqual(self.go()["sent"], 1)


class StopTests(Base):
    def test_no_email_address(self):
        self.lead(email="")
        self.assertEqual(self.go()["sent"], 0)

    def test_status_and_flags_stop_it(self):
        self.lead("A", "a@example.com", status="not_a_fit")
        self.lead("B", "b@example.com", status="converted")
        self.lead("C", "c@example.com", email_opt_out=True)
        self.lead("D", "d@example.com", sequence_stopped=True)
        self.assertEqual(self.go()["sent"], 0)

    def test_speaking_with_them_stops_it_but_a_miss_does_not(self):
        a, b = self.lead("A", "a@example.com"), self.lead("B", "b@example.com")
        leads.log_call(a, self.boss, "reached")
        leads.log_call(b, self.boss, "no_answer")
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertTrue(a.sequence_stopped)
        self.assertFalse(b.sequence_stopped)
        self.go()
        self.assertEqual([m.to[0] for m in mail.outbox], ["b@example.com"])

    def test_not_interested_and_wrong_number_stop_it(self):
        for outcome in ("not_interested", "wrong_number", "appointment"):
            p = self.lead(outcome, f"{outcome}@example.com")
            leads.log_call(p, self.boss, outcome)
            p.refresh_from_db()
            self.assertTrue(p.sequence_stopped, outcome)


class UnsubscribeTests(Base):
    def test_page_asks_then_button_stops(self):
        p = self.lead()
        url = reverse("sequence_unsubscribe", args=[ls.unsubscribe_token(p)])
        r = self.client.get(url)
        self.assertContains(r, 'id="unsub"')
        p.refresh_from_db()
        self.assertFalse(p.email_opt_out)                      # opening it does nothing
        self.assertContains(self.client.post(url), "You are unsubscribed")
        p.refresh_from_db()
        self.assertTrue(p.email_opt_out)
        self.assertEqual(self.go()["sent"], 0)

    def test_bad_link(self):
        self.assertContains(self.client.get(reverse("sequence_unsubscribe", args=["nonsense"])), "not valid")
        self.assertContains(self.client.post(reverse("sequence_unsubscribe", args=["nonsense"])), "not valid")

    def test_works_when_logged_out(self):
        p = self.lead()
        self.client.logout()
        self.assertEqual(self.client.get(reverse("sequence_unsubscribe", args=[ls.unsubscribe_token(p)])).status_code, 200)


class SetupPageTests(Base):
    def post(self, rows, enabled=True):
        data = {"days": [r[0] for r in rows], "subject": [r[1] for r in rows], "body": [r[2] for r in rows]}
        if enabled:
            data["enabled"] = "on"
        return self.client.post(reverse("lead_sequence"), data)

    def test_defaults_shown_and_preview(self):
        r = self.client.get(reverse("lead_sequence"))
        self.assertContains(r, "Thanks for reaching out to {company}")
        self.assertContains(r, "Hi Sam,")

    def test_save_edit_add_and_delete(self):
        self.post([("0", "One", "Body one"), ("5", "Two", "Body two")])
        self.assertEqual([(s.days_after, s.subject) for s in self.seq.steps.all()], [(0, "One"), (5, "Two")])
        self.post([("2", "Only", "Body")])
        self.assertEqual(self.seq.steps.count(), 1)
        self.assertContains(self.client.get(reverse("lead_sequence") + "?add=1"), "New email")

    def test_validation(self):
        for rows in ([("0", "", "x")], [("3", "A", "x"), ("1", "B", "y")], [("x", "A", "y")], [("500", "A", "y")]):
            before = list(self.seq.steps.values_list("subject", flat=True))
            self.post(rows)
            self.assertEqual(list(self.seq.steps.values_list("subject", flat=True)), before)

    def test_turning_on_sets_the_day(self):
        self.seq.enabled, self.seq.enabled_on = False, None
        self.seq.save()
        self.post([("0", "A", "x")])
        self.seq.refresh_from_db()
        self.assertTrue(self.seq.enabled)
        self.assertEqual(self.seq.enabled_on, timezone.localdate())

    def test_needs_permission(self):
        self.client.force_login(self.limited_user("view_job"))
        self.assertEqual(self.client.get(reverse("lead_sequence")).status_code, 403)
