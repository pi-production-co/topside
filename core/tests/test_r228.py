from unittest import mock

from django.urls import reverse

from core import call_queue, calls, leads
from core.models import CallRecord, CallSettings, Employee, Prospect, Snippet
from core.tests.common import DashboardBase


class PowerDialTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.emp = Employee.objects.create(name="Rep", user=self.boss, phone="501-555-0111", active=True)
        self.a = Prospect.objects.create(name="Ann Lee", phone="501-555-0101", assigned_to=self.emp)
        self.b = Prospect.objects.create(name="Bo Ray", phone="501-555-0102", assigned_to=self.emp)
        s = CallSettings.current()
        s.enabled = True
        s.save()
        for p in (mock.patch.object(calls, "configured", return_value=True),):
            p.start()
            self.addCleanup(p.stop)

    def test_logging_in_auto_mode_returns_with_go(self):
        r = self.client.post(reverse("prospect_log_call", args=[self.a.pk]), {"outcome": "voicemail", "next": "queue", "auto": "1"})
        self.assertIn("auto=1&go=1", r["Location"])
        r = self.client.post(reverse("prospect_log_call", args=[self.a.pk]), {"outcome": "voicemail", "next": "queue"})
        self.assertNotIn("auto", r["Location"])

    def test_countdown_only_when_go(self):
        r = self.client.get(reverse("call_queue") + "?auto=1&go=1")
        self.assertContains(r, 'id="cq-countdown"')
        self.assertContains(r, 'name="auto"')
        r = self.client.get(reverse("call_queue") + "?auto=1")
        self.assertNotContains(r, 'id="cq-countdown"')
        r = self.client.get(reverse("call_queue") + "?go=1")                 # go without power dial does nothing
        self.assertNotContains(r, 'id="cq-countdown"')
        r = self.client.get(reverse("call_queue") + "?auto=1&go=1&p=%d" % self.b.pk)    # a picked person never auto-dials
        self.assertNotContains(r, 'id="cq-countdown"')

    def test_start_keeps_auto_without_go(self):
        with mock.patch.object(calls, "start_outbound"):
            r = self.client.post(reverse("call_start"), {"prospect": self.a.pk, "next": "queue", "auto": "1"})
        self.assertIn("auto=1", r["Location"])
        self.assertNotIn("go=1", r["Location"])

    def test_today_counts_and_scripts(self):
        CallRecord.objects.create(direction="out", employee=self.emp)
        leads.log_call(self.a, self.boss, "reached")
        leads.log_call(self.b, self.boss, "voicemail")
        self.assertEqual(call_queue.today_counts(self.boss), {"dials": 1, "talked": 1, "logged": 2})
        Prospect.objects.create(name="Cy Dee", phone="501-555-0103", assigned_to=self.emp)
        Snippet.objects.create(name="My script", kind="script", body="Hi {first_name}, {rep} here", position=50)
        r = self.client.get(reverse("call_queue"))
        self.assertContains(r, "cq-today")
        self.assertContains(r, "cq-scripts")
