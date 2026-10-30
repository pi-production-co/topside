"""Tests: scheduled posts (core/marketing_schedule.py)."""
import os
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from .. import facebook, marketing, marketing_schedule as ms
from ..models import MarketingSettings
from .test_r254 import FbBase

TZ = ZoneInfo("America/Chicago")
FRI_9 = datetime(2026, 10, 30, 9, 0, tzinfo=TZ)


class Sched(FbBase):
    def setUp(self):
        super().setUp()
        self.connect()

    def ready(self, **kw):
        p = self.approved()
        for k, v in kw.items():
            setattr(p, k, v)
        p.save()
        return p

    def test_next_slot_uses_hour_skips_weekends_and_taken_days(self):
        s = MarketingSettings.current(); s.post_hour = 11; s.save()
        a = ms.next_slot(FRI_9)
        self.assertEqual(timezone.localtime(a).strftime("%a %H:%M"), "Fri 11:00")
        p = self.ready()
        ms.schedule(p, self.boss, a, now=FRI_9)
        b = ms.next_slot(FRI_9)
        self.assertEqual(timezone.localtime(b).strftime("%a %H:%M"), "Mon 11:00")      # Sat and Sun skipped
        s.weekdays_only = False; s.save()
        self.assertEqual(timezone.localtime(ms.next_slot(FRI_9)).strftime("%a"), "Sat")

    def test_past_slot_today_moves_to_tomorrow(self):
        late = FRI_9.replace(hour=15)
        self.assertEqual(timezone.localtime(ms.next_slot(late)).strftime("%a"), "Mon")

    def test_rules(self):
        d = self.post(status="draft", caption_facebook="x")
        with self.assertRaises(marketing.MarketingError):
            ms.schedule(d, self.boss, now=FRI_9)
        p = self.ready()
        u = self.limited_user("view_marketingpost", "add_marketingpost")
        with self.assertRaises(marketing.MarketingError):
            ms.schedule(p, u, now=FRI_9)
        with self.assertRaises(marketing.MarketingError):
            ms.schedule(p, self.boss, FRI_9 - timedelta(hours=1), now=FRI_9)
        with self.assertRaises(marketing.MarketingError):
            ms.schedule(p, self.boss, FRI_9 + timedelta(days=120), now=FRI_9)
        facebook.disconnect()
        with self.assertRaises(marketing.MarketingError):
            ms.schedule(p, self.boss, now=FRI_9)

    def test_run_due_posts_only_due_ones(self):
        p, q = self.ready(), self.ready()
        ms.schedule(p, self.boss, FRI_9 + timedelta(hours=1), now=FRI_9)
        ms.schedule(q, self.boss, FRI_9 + timedelta(days=3), now=FRI_9)
        with mock.patch.object(facebook, "_post_multipart", return_value={"post_id": "9_1"}) as m:
            self.assertEqual(ms.run_due(FRI_9 + timedelta(hours=2)), {"posted": 1, "failed": 0})
            self.assertEqual(ms.run_due(FRI_9 + timedelta(hours=3)), {"posted": 0, "failed": 0})
        self.assertEqual(m.call_count, 1)
        p.refresh_from_db(); q.refresh_from_db()
        self.assertEqual((p.facebook_post_id, p.scheduled_for), ("9_1", None))
        self.assertIsNotNone(q.scheduled_for)

    def test_failure_is_recorded_not_retried(self):
        p = self.ready()
        ms.schedule(p, self.boss, FRI_9 + timedelta(hours=1), now=FRI_9)
        with mock.patch.object(facebook, "_post_multipart", side_effect=facebook.FacebookError("nope")) as m:
            self.assertEqual(ms.run_due(FRI_9 + timedelta(hours=2))["failed"], 1)
            ms.run_due(FRI_9 + timedelta(hours=3))
        self.assertEqual(m.call_count, 1)
        p.refresh_from_db()
        self.assertIn("Scheduled post failed", p.facebook_error)
        self.assertIsNone(p.scheduled_for)

    def test_removed_ok_or_lost_rights_stop_the_post(self):
        p = self.ready()
        ms.schedule(p, self.boss, FRI_9 + timedelta(hours=1), now=FRI_9)
        marketing.set_ok(self.j, False)
        with mock.patch.object(facebook, "_post_multipart") as m:
            self.assertEqual(ms.run_due(FRI_9 + timedelta(hours=2))["failed"], 1)
        m.assert_not_called()
        p2 = self.ready()
        marketing.set_ok(self.j, True)
        ms.schedule(p2, self.boss, FRI_9 + timedelta(hours=1), now=FRI_9)
        p2.scheduled_by = self.limited_user("view_task"); p2.save()
        with mock.patch.object(facebook, "_post_multipart") as m:
            self.assertEqual(ms.run_due(FRI_9 + timedelta(hours=2))["failed"], 1)
        m.assert_not_called()

    def test_editing_cancels_the_schedule(self):
        p = self.ready()
        ms.schedule(p, self.boss, FRI_9 + timedelta(hours=1), now=FRI_9)
        marketing.save_choices(p, photo_ids=[self.after.pk], layout="single", shape="square", logo=True, blurs={})
        p.refresh_from_db()
        self.assertIsNone(p.scheduled_for)
        self.assertEqual(p.status, "draft")

    def test_page_schedule_unschedule_and_settings(self):
        p = self.ready()
        self.client.force_login(self.boss)
        url = reverse("marketing_post", args=[p.pk])
        self.assertContains(self.client.get(url), "Schedule for")
        self.client.post(url, {"action": "schedule", "when": "next"})
        p.refresh_from_db()
        self.assertIsNotNone(p.scheduled_for)
        self.assertContains(self.client.get(reverse("marketing_home")), "Scheduled")
        self.client.post(url, {"action": "unschedule"})
        p.refresh_from_db()
        self.assertIsNone(p.scheduled_for)
        when = (timezone.localtime() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        self.client.post(url, {"action": "schedule", "when": "", "when_at": when})
        p.refresh_from_db()
        self.assertIsNotNone(p.scheduled_for)
        self.client.post(reverse("marketing_settings"), {"post_hour": "14", "weekdays_only": ""})
        s = MarketingSettings.current()
        self.assertEqual((s.post_hour, s.weekdays_only), (14, False))

    def test_cron_runs_it(self):
        p = self.ready()
        ms.schedule(p, self.boss, timezone.now() + timedelta(hours=1))
        type(p).objects.filter(pk=p.pk).update(scheduled_for=timezone.now() - timedelta(minutes=5))
        with mock.patch.object(facebook, "_post_multipart", return_value={"post_id": "1_1"}):
            call_command("send_reminders")
        p.refresh_from_db()
        self.assertEqual(p.facebook_post_id, "1_1")
