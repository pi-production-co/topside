"""Tests: weather-aware scheduling page (r175)."""
# ruff: noqa
from datetime import date, datetime, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .. import weather, weather_plan as wp
from ..models import Communication, ScheduleEntry
from .common import PhotoBase


def next_weekday(n=2):
    d = timezone.localdate() + timedelta(days=n)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def at(day, h=8):
    return timezone.make_aware(datetime(day.year, day.month, day.day, h))


class Base(PhotoBase):
    def setUp(self):
        super().setUp()
        self.day = next_weekday(1)
        self.fc = {self.day + timedelta(days=i): {"rain_pct": 10, "rain_in": 0, "wind_mph": 5, "risky": False, "text": ""} for i in range(-1, 12)}
        self.fc[self.day] = {"rain_pct": 80, "rain_in": 0.4, "wind_mph": 8, "risky": True, "text": "80% rain"}
        for p in (mock.patch.object(weather, "forecast", lambda today=None: self.fc), mock.patch("core.sms.configured", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        self.contact = self.job1.primary_contact
        self.contact.phone = "(501) 555-0142"
        self.contact.save()
        self.entry = ScheduleEntry.objects.create(job=self.job1, kind="tearoff", starts_at=at(self.day), ends_at=at(self.day, 16))
        self.boss = get_user_model().objects.create_superuser("wboss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        self.sent = []
        p = mock.patch("core.sms.send", lambda to, body: self.sent.append((to, body)) or "SM1")
        p.start()
        self.addCleanup(p.stop)

    def post(self, **kw):
        data = {"entry": self.entry.pk, "day": self.day.isoformat(), **kw}
        return self.client.post(reverse("weather_action"), data, follow=True)


class PlanTests(Base):
    def test_at_risk_lists_the_visit_and_a_dry_suggestion(self):
        days = wp.at_risk()
        self.assertEqual(len(days), 1)
        self.assertEqual(days[0]["date"], self.day)
        self.assertEqual(days[0]["rows"][0]["entry"], self.entry)
        self.assertTrue(days[0]["rows"][0]["can_text"])
        self.assertGreater(days[0]["suggest"], self.day)
        self.assertTrue(wp.is_workday(days[0]["suggest"]))

    def test_suggestion_skips_weekends_and_other_risky_days(self):
        nxt = self.day + timedelta(days=1)
        self.fc[nxt] = {"rain_pct": 90, "rain_in": 1, "wind_mph": 3, "risky": True, "text": "90% rain"}
        s = wp.next_dry_day(self.day, self.fc)
        self.assertGreater(s, nxt)
        self.assertLess(s.weekday(), 5)

    def test_clear_forecast_means_no_rows(self):
        self.fc[self.day]["risky"] = False
        self.assertEqual(wp.at_risk(), [])

    def test_deliveries_and_done_visits_not_at_risk(self):
        self.entry.status = "done"
        self.entry.save()
        ScheduleEntry.objects.create(job=self.job1, kind="delivery", starts_at=at(self.day), ends_at=at(self.day, 10))
        self.assertEqual(wp.at_risk(), [])

    def test_no_text_rows_explain_why(self):
        self.contact.sms_opt_out = True
        self.contact.save()
        row = wp.at_risk()[0]["rows"][0]
        self.assertFalse(row["can_text"])
        self.assertIn("not to get texts", row["why"])


class ActionTests(Base):
    def test_move_reschedules_and_keeps_history(self):
        new = wp.next_dry_day(self.day, self.fc)
        r = self.post(act="move", new_day=new.isoformat())
        self.assertEqual(r.status_code, 200)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.status, "rained_out")
        moved = ScheduleEntry.objects.get(rescheduled_from=self.entry)
        self.assertEqual(timezone.localtime(moved.starts_at).date(), new)
        self.assertEqual(moved.status, "planned")
        self.assertEqual(self.sent, [])

    def test_move_with_text_sends_the_moved_message_and_logs_it(self):
        new = wp.next_dry_day(self.day, self.fc)
        self.post(act="move", new_day=new.isoformat(), text="1")
        self.assertEqual(len(self.sent), 1)
        self.assertIn("moved your tear-off", self.sent[0][1])
        self.assertIn(f"{new:%A}", self.sent[0][1])
        self.assertTrue(Communication.objects.filter(job=self.job1, channel="sms", direction="out").exists())

    def test_text_failure_does_not_undo_the_move(self):
        self.contact.sms_opt_out = True
        self.contact.save()
        new = wp.next_dry_day(self.day, self.fc)
        r = self.post(act="move", new_day=new.isoformat(), text="1")
        self.assertTrue(ScheduleEntry.objects.filter(rescheduled_from=self.entry).exists())
        self.assertContains(r, "not texted")
        self.assertEqual(self.sent, [])

    def test_cannot_move_to_weekend_or_earlier_day(self):
        sat = self.day + timedelta(days=(5 - self.day.weekday()) % 7 or 7)
        r = self.post(act="move", new_day=sat.isoformat())
        self.assertContains(r, "Pick a weekday")
        r = self.post(act="move", new_day=(self.day - timedelta(days=1)).isoformat())
        self.assertContains(r, "Pick a weekday")
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.status, "planned")

    def test_rain_out_only(self):
        self.post(act="rain")
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.status, "rained_out")
        self.assertFalse(ScheduleEntry.objects.filter(rescheduled_from=self.entry).exists())

    def test_heads_up_text(self):
        self.post(act="text")
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Rain is in the forecast", self.sent[0][1])
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.status, "planned")

    def test_consent_rule_blocks_text(self):
        from ..models import BrandSettings
        b = BrandSettings.objects.first() or BrandSettings()
        b.texts_need_consent = True
        b.save()
        r = self.post(act="text")
        self.assertEqual(self.sent, [])
        self.assertContains(r, "not agreed")

    def test_multi_day_visit_only_moves_the_rainy_day(self):
        self.entry.ends_at = at(self.day + timedelta(days=2), 16)
        self.entry.save()
        new = wp.next_dry_day(self.day, self.fc)
        self.post(act="move", new_day=new.isoformat())
        live = ScheduleEntry.objects.filter(job=self.job1).exclude(status__in=["rained_out", "cancelled"])
        self.assertTrue(live.count() >= 2)

    def test_bad_input_is_a_message_not_an_error(self):
        r = self.client.post(reverse("weather_action"), {"entry": "x", "day": "nope", "act": "move"}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "not found")


class PageTests(Base):
    def test_page_shows_visit_and_buttons(self):
        r = self.client.get(reverse("weather_watch"))
        self.assertContains(r, "Weather watch")
        self.assertContains(r, "80% rain")
        self.assertContains(r, self.contact.name)
        self.assertContains(r, "Move visit")

    def test_empty_state(self):
        self.fc[self.day]["risky"] = False
        self.assertContains(self.client.get(reverse("weather_watch")), "No roof visits fall on a rainy")

    def test_permissions(self):
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(reverse("weather_watch")).status_code, 403)
        self.assertEqual(self.client.post(reverse("weather_action"), {}).status_code, 403)

    def test_get_on_action_redirects(self):
        self.assertEqual(self.client.get(reverse("weather_action")).status_code, 302)


class InspectionListStart(Base):
    def test_find_and_start_from_the_list(self):
        r = self.client.get(reverse("inspections"), {"find": self.job1.primary_contact.name[:4]})
        self.assertContains(r, "New inspection")
        self.assertContains(r, "Start inspection")
        r = self.client.post(reverse("inspection_start", args=[self.job1.pk]))
        self.assertEqual(r.status_code, 302)
        from ..models import Inspection
        self.assertTrue(Inspection.objects.filter(job=self.job1).exists())

    def test_no_match_message(self):
        self.assertContains(self.client.get(reverse("inspections"), {"find": "zzzzqq"}), "No jobs match")
