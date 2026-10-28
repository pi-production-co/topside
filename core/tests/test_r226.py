from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from core import leads, lead_timeline
from core.models import CallRecord, Employee, Prospect, SequenceSend
from core.tests.common import DashboardBase


class TimelineTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.p = Prospect.objects.create(name="Ann Lee", phone="501-555-0101", source="Website", interest="insurance", notes="Website request, Oct 1")

    def test_events(self):
        now = timezone.now()
        Prospect.objects.filter(pk=self.p.pk).update(created_at=now - timedelta(days=1))
        self.p.refresh_from_db()
        leads.log_call(self.p, self.boss, "reached", "Wants Thursday", now=now - timedelta(hours=3))
        c = CallRecord.objects.create(direction="out", prospect=self.p, answered=True, duration_seconds=125, started_at=now - timedelta(hours=2), recording_sid="RE1")
        leads.log_call(self.p, self.boss, "reached", text="(through Topside) x", now=c.started_at)
        CallRecord.objects.create(direction="in", prospect=self.p, voicemail=True, started_at=now - timedelta(hours=1))
        SequenceSend.objects.create(prospect=self.p, sent_to="a@x.com", subject="Hello", step_number=1, sent_at=now - timedelta(minutes=30))
        ev = lead_timeline.build(self.p)
        titles = [e["title"] for e in ev]
        self.assertEqual(titles[0], "Automatic email 1 sent")
        self.assertIn("They called (voicemail)", titles)
        self.assertIn("Called them (answered, 2 min 05 s)", titles)
        self.assertIn("Spoke with them", titles)                         # the hand-logged call
        self.assertEqual(sum(1 for e in ev if e["kind"] in ("call", "logged")), 3)   # the through-Topside log line is folded into its call
        self.assertEqual(ev[-1]["kind"], "created")
        self.assertTrue(any(e["audio"] == c.pk for e in ev))

    def test_page_and_log_from_it(self):
        r = self.client.get(reverse("prospect_timeline", args=[self.p.pk]))
        self.assertContains(r, "lead-timeline")
        self.assertContains(r, "Website request, Oct 1")
        r = self.client.post(reverse("prospect_log_call", args=[self.p.pk]), {"outcome": "voicemail", "text": "left msg", "next": "timeline"})
        self.assertRedirects(r, reverse("prospect_timeline", args=[self.p.pk]))
        self.assertContains(self.client.get(reverse("prospect_timeline", args=[self.p.pk])), "No answer, left a message")

    def test_link_from_prospect_page_and_permission(self):
        self.assertContains(self.client.get(reverse("admin:core_prospect_change", args=[self.p.pk])), "See the full timeline")
        self.client.force_login(self.limited_user("view_job"))
        self.assertEqual(self.client.get(reverse("prospect_timeline", args=[self.p.pk])).status_code, 403)
