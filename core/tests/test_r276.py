"""Tests: after-hours alerts to the on-call people (core/after_hours.py), with Twilio faked."""
# ruff: noqa
import os
from datetime import datetime, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .. import after_hours, calls, oncall, sms, texting
from ..models import (AfterHoursAlert, AfterHoursSettings, CallRecord, CallSettings, Contact, Employee, IntakeAnswer, LeadLog, OnCallWeek,
                      Prospect, TextMessage)
from .common import DashboardBase

ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100"}


def at(day, hour, minute=0):
    return timezone.make_aware(datetime(2026, 11, day, hour, minute))


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        self.post = mock.patch.object(sms, "_post", return_value={"sid": "SM1"})
        self.post_mock = self.post.start()
        self.addCleanup(self.post.stop)
        self.s = AfterHoursSettings.current()
        self.s.enabled, self.s.by_email = True, False
        self.s.save()
        self.est = Employee.objects.create(name="Ed Estimator", role="sales", phone="501-555-0201")
        self.t1 = Employee.objects.create(name="Tia Tech", role="laborer", phone="501-555-0202")
        self.t2 = Employee.objects.create(name="Tom Tech", role="laborer", phone="501-555-0203")
        self.owner = Employee.objects.create(name="Olive Owner", role="owner", phone="501-555-0204")
        w = OnCallWeek.objects.create(week_start=oncall.monday(at(4, 12).date()), estimator=self.est)
        w.techs.set([self.t1, self.t2])
        self.night = at(4, 21)            # Wednesday 9 PM
        self.day = at(4, 10)              # Wednesday 10 AM

    def sent_to(self):
        return [c.args[1] if len(c.args) > 1 else c.kwargs.get("fields", {}).get("To") for c in self.post_mock.call_args_list]

    def numbers(self):
        out = []
        for c in self.post_mock.call_args_list:
            fields = next((a for a in c.args if isinstance(a, dict)), c.kwargs.get("fields", {}))
            out.append(fields.get("To"))
        return out


class HoursTests(Base):
    def test_hours_and_weekends(self):
        self.assertTrue(after_hours.is_after_hours(self.night, self.s))
        self.assertTrue(after_hours.is_after_hours(at(4, 6, 30), self.s))
        self.assertFalse(after_hours.is_after_hours(self.day, self.s))
        self.assertTrue(after_hours.is_after_hours(at(7, 11), self.s))            # Saturday
        self.s.weekends_count = False
        self.assertFalse(after_hours.is_after_hours(at(7, 11), self.s))


class WebTests(Base):
    def lead(self, **kw):
        return Prospect.objects.create(name="Pat Lee", phone="501-555-0101", city="Conway", state="AR", **kw)

    def test_normal_request_goes_to_the_estimator_only(self):
        a = after_hours.web_request(self.lead(), now=self.night)
        self.assertEqual(a.kind, "web")
        self.assertEqual(self.numbers(), ["+15015550201"])

    def test_leaking_now_also_goes_to_techs(self):
        p = self.lead()
        IntakeAnswer.objects.create(prospect=p, label="Is the roof leaking right now?", answer="Yes")
        a = after_hours.web_request(p, now=self.night)
        self.assertEqual(a.kind, "leak")
        self.assertEqual(sorted(self.numbers()), ["+15015550201", "+15015550202", "+15015550203"])
        self.assertIn("LEAKING NOW", str(self.post_mock.call_args_list[0]))

    def test_daytime_sends_nothing(self):
        self.assertIsNone(after_hours.web_request(self.lead(), now=self.day))
        self.post_mock.assert_not_called()

    def test_off_or_kind_off_sends_nothing(self):
        self.s.on_web = False
        self.s.save()
        self.assertIsNone(after_hours.web_request(self.lead(), now=self.night))
        self.s.on_web, self.s.enabled = True, False
        self.s.save()
        self.assertIsNone(after_hours.web_request(self.lead(), now=self.night))

    def test_same_number_not_alerted_twice_quickly(self):
        p = self.lead()
        self.assertIsNotNone(after_hours.web_request(p, now=self.night))
        self.assertIsNone(after_hours.web_request(p, True, now=self.night + timedelta(minutes=5)))
        self.assertIsNotNone(after_hours.web_request(p, True, now=self.night + timedelta(minutes=20)))

    def test_nobody_on_call_falls_back_to_owner(self):
        OnCallWeek.objects.all().delete()
        a = after_hours.web_request(self.lead(), now=self.night)
        self.assertEqual(self.numbers(), ["+15015550204"])
        self.assertIn("Nobody is set as on call", a.summary)

    def test_public_form_triggers_it(self):
        with mock.patch.object(after_hours.timezone, "now", return_value=self.night):
            r = self.client.post(reverse("request_estimate"), {"name": "Sam New", "phone": "501-555-0188", "email": "s@x.com", "address": "1 Oak", "city": "Conway",
                                                               "zip_code": "72032", "need": "repair", "message": "help"})
        self.assertEqual(r.status_code, 200)
        a = AfterHoursAlert.objects.get()
        self.assertIn("Sam New", a.summary)
        self.assertEqual(self.numbers(), ["+15015550201"])


class TextAndVoicemailTests(Base):
    def test_customer_text_after_hours(self):
        Contact.objects.create(name="Pat Lee", phone="501-555-0101")
        texting.ingest("+15015550101", "My roof is leaking!", sid="SMa", now=self.night)
        self.assertEqual(self.numbers(), ["+15015550201"])
        a = AfterHoursAlert.objects.get()
        self.assertEqual(a.kind, "text")
        texting.ingest("+15015550101", "Hello??", sid="SMb", now=self.night + timedelta(minutes=10))
        self.assertEqual(AfterHoursAlert.objects.count(), 1)            # same number: quiet for an hour

    def test_stop_is_not_an_alert_and_daytime_text_is_not_either(self):
        texting.ingest("+15015550101", "STOP", sid="SMc", now=self.night)
        texting.ingest("+15015550102", "hi", sid="SMd", now=self.day)
        self.assertEqual(AfterHoursAlert.objects.count(), 0)

    def test_voicemail_alert(self):
        rec = CallRecord.objects.create(direction="in", customer_number="+15015550101", voicemail=True, status="voicemail", recording_sid="RE1", recording_seconds=20, started_at=self.night)
        with mock.patch.object(after_hours.timezone, "now", return_value=self.night):
            calls.finalize(rec)
        self.assertEqual(AfterHoursAlert.objects.get().kind, "voicemail")
        self.assertEqual(self.numbers(), ["+15015550201"])


class NudgeTests(Base):
    def make(self):
        p = Prospect.objects.create(name="Pat Lee", phone="501-555-0101")
        a = after_hours.web_request(p, now=self.night)
        self.post_mock.reset_mock()
        return p, a

    def test_nudge_after_30_minutes_goes_to_estimator_and_owner_once(self):
        self.make()
        r = after_hours.run_auto(self.night + timedelta(minutes=31))
        self.assertEqual(r["nudges"], 1)
        self.assertEqual(sorted(self.numbers()), ["+15015550201", "+15015550204"])
        self.post_mock.reset_mock()
        self.assertEqual(after_hours.run_auto(self.night + timedelta(minutes=90))["nudges"], 0)

    def test_no_nudge_before_30_minutes(self):
        self.make()
        self.assertEqual(after_hours.run_auto(self.night + timedelta(minutes=20))["nudges"], 0)

    def test_no_nudge_when_someone_texted_back(self):
        self.make()
        TextMessage.objects.create(direction="out", phone="+15015550101", body="On my way", created_at=self.night + timedelta(minutes=10))
        self.assertEqual(after_hours.run_auto(self.night + timedelta(minutes=31))["nudges"], 0)

    def test_no_nudge_when_a_call_was_logged(self):
        p, _ = self.make()
        LeadLog.objects.create(prospect=p, outcome="reached", at=self.night + timedelta(minutes=12))
        self.assertEqual(after_hours.run_auto(self.night + timedelta(minutes=31))["nudges"], 0)

    def test_undelivered_alert_is_retried(self):
        self.est.phone = ""
        self.est.save()
        p = Prospect.objects.create(name="Pat Lee", phone="501-555-0101")
        a = after_hours.web_request(p, now=self.night)
        self.assertIsNone(a.alerted_at)
        self.est.phone = "501-555-0201"
        self.est.save()
        self.assertEqual(after_hours.run_auto(self.night + timedelta(minutes=30))["retried"], 1)


class PageTests(Base):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("ahboss", "b@x.com", "pw")
        self.client.force_login(self.boss)

    def test_page_shows_who_and_saves(self):
        with mock.patch("django.utils.timezone.now", return_value=self.night):      # the on-call week made in setUp, not whatever week it is today
            r = self.client.get(reverse("after_hours"))
        self.assertContains(r, "After-hours alerts")
        self.assertContains(r, "Ed Estimator")
        r = self.client.post(reverse("after_hours"), {"enabled": "on", "day_start_hour": "8", "day_end_hour": "17", "nudge_minutes": "45", "on_web": "on", "by_text": "on"}, follow=True)
        self.assertContains(r, "Saved")
        s = AfterHoursSettings.current()
        self.assertEqual((s.day_start_hour, s.day_end_hour, s.nudge_minutes, s.on_text, s.weekends_count), (8, 17, 45, False, False))

    def test_needs_permission(self):
        self.client.force_login(get_user_model().objects.create_user("nobody4", password="pw", is_staff=True))
        self.assertEqual(self.client.get(reverse("after_hours")).status_code, 403)
