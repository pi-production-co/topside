"""Tests: scheduled report emails (core/report_mail.py, core/report_mail_views.py)."""
# ruff: noqa
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.core import mail
from django.urls import reverse

from .. import report_mail as rm
from ..models import Employee, ReportEmail, SavedReport
from .common import DashboardBase

TZ = ZoneInfo("America/Chicago")
MON_8 = datetime(2026, 11, 2, 8, 0, tzinfo=TZ)           # a Monday


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        p = mock.patch("core.estimates.email_ready", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.boss_emp = Employee.objects.create(name="Boss Man", role="owner", email="boss@acme.test", user=self.boss, active=True)
        self.field = Employee.objects.create(name="Field Guy", role="laborer", email="field@acme.test", active=True)

    def sched(self, **kw):
        d = dict(name="Monday numbers", kind="sales", frequency="weekly", weekday=0, send_hour=7, enabled=True)
        d.update(kw)
        s = ReportEmail.objects.create(**d)
        s.recipients.add(self.boss_emp)
        return s


class When(Base):
    def test_weekly_fires_on_its_day_after_its_hour_once(self):
        s = self.sched()
        self.assertTrue(rm.is_due(s, MON_8))
        self.assertFalse(rm.is_due(s, MON_8.replace(hour=6)))
        self.assertFalse(rm.is_due(s, MON_8 + timedelta(days=1)))
        s.last_sent_on = MON_8.date()
        self.assertFalse(rm.is_due(s, MON_8))

    def test_daily_and_monthly_and_off(self):
        self.assertTrue(rm.is_due(self.sched(frequency="daily"), MON_8 + timedelta(days=2)))
        self.assertTrue(rm.is_due(self.sched(frequency="monthly", month_day=2), MON_8))
        self.assertFalse(rm.is_due(self.sched(frequency="monthly", month_day=3), MON_8))
        self.assertFalse(rm.is_due(self.sched(enabled=False), MON_8))


class Sending(Base):
    def test_run_due_emails_each_person_with_the_table_attached_once(self):
        s = self.sched()
        out = rm.run_due(MON_8)
        self.assertEqual(out["sent"], 1)
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ["boss@acme.test"])
        self.assertIn("Monday numbers", m.subject)
        self.assertTrue(m.attachments and m.attachments[0][0].startswith("sales-report-"))
        self.assertIn("Estimator", m.body)
        s.refresh_from_db()
        self.assertEqual(s.last_sent_on, MON_8.date())
        self.assertIn("Sent to 1", s.last_result)
        self.assertEqual(rm.run_due(MON_8 + timedelta(hours=1))["sent"], 0)

    def test_people_who_could_not_open_the_report_are_skipped_and_named(self):
        s = self.sched()
        s.recipients.add(self.field)
        r = rm.send(s, MON_8)
        self.assertEqual(r["sent"], 1)
        self.assertIn("Field Guy (cannot open this report)", r["skipped"])
        self.assertEqual([m.to for m in mail.outbox], [["boss@acme.test"]])

    def test_no_email_set_up_waits_instead_of_marking_it_sent(self):
        s = self.sched()
        with mock.patch("core.estimates.email_ready", return_value=False):
            self.assertEqual(rm.run_due(MON_8)["sent"], 0)
        s.refresh_from_db()
        self.assertIsNone(s.last_sent_on)
        self.assertEqual(len(mail.outbox), 0)

    def test_margin_and_saved_reports_build(self):
        rm.send(self.sched(kind="margin", name="Margin"), MON_8)
        sv = SavedReport.objects.create(name="Open jobs", subject="jobs", query="subject=jobs", owner=self.boss, shared=True)
        rm.send(self.sched(kind="saved", saved_report=sv, name="Open jobs"), MON_8)
        self.assertEqual(len(mail.outbox), 2)
        self.assertTrue(mail.outbox[0].attachments[0][0].startswith("margin-"))

    def test_a_failing_schedule_is_noted_and_does_not_stop_others(self):
        a = self.sched(name="A")
        self.sched(name="B")
        with mock.patch.object(rm, "build_message", side_effect=[RuntimeError("x"), (("S", "t", "<p>h</p>", ("a.csv", "x")))]):
            out = rm.run_due(MON_8)
        self.assertEqual((out["failed"], out["sent"]), (1, 1))
        a.refresh_from_db()
        self.assertIn("Failed", a.last_result)


class Pages(Base):
    def post_new(self, **kw):
        d = {"name": "Weekly", "kind": "sales", "frequency": "weekly", "weekday": "0", "send_hour": "7", "month_day": "1", "period": "ytd", "recipients": [self.boss_emp.pk]}
        d.update(kw)
        return self.client.post(reverse("report_email_new"), d)

    def test_create_toggle_test_and_delete(self):
        self.assertContains(self.client.get(reverse("report_emails")), "Report emails")
        self.assertEqual(self.post_new().status_code, 302)
        s = ReportEmail.objects.get()
        self.assertFalse(s.enabled)
        self.client.post(reverse("report_email_action", args=[s.pk]), {"do": "toggle"})
        s.refresh_from_db()
        self.assertTrue(s.enabled)
        self.client.post(reverse("report_email_action", args=[s.pk]), {"do": "test"})
        self.assertEqual(len(mail.outbox), 1)
        self.client.post(reverse("report_email_action", args=[s.pk]), {"do": "delete"})
        self.assertEqual(ReportEmail.objects.count(), 0)

    def test_cannot_pick_someone_who_cannot_see_the_report(self):
        r = self.post_new(recipients=[self.boss_emp.pk, self.field.pk])
        self.assertContains(r, "Field Guy cannot open this report")
        self.assertEqual(ReportEmail.objects.count(), 0)

    def test_name_is_required_and_saved_report_must_be_picked(self):
        self.assertContains(self.post_new(name=""), "Give it a name")
        self.assertContains(self.post_new(kind="saved"), "Pick which saved report")

    def test_someone_without_report_access_is_refused(self):
        self.limited_user("view_scheduleentry")
        self.assertEqual(self.client.get(reverse("report_emails")).status_code, 403)
        self.assertEqual(self.client.get(reverse("report_email_new")).status_code, 403)
