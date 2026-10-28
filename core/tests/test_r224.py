from datetime import datetime, timedelta
from unittest import mock

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core import lead_alerts, leads
from core.models import Employee, LeadAlertSettings, Prospect
from core.tests.common import DashboardBase


def at(hour, day=15):
    return timezone.make_aware(datetime(2026, 10, day, hour, 0))


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AlertTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.rep = Employee.objects.create(name="Rep One", phone="501-555-0111", email="rep@x.com", active=True)
        self.boss_emp = Employee.objects.create(name="Boss", phone="501-555-0122", email="", active=True)
        s = LeadAlertSettings.current()
        s.enabled, s.enabled_on = True, at(0, 1)
        s.save()
        s.watchers.add(self.boss_emp)
        p = mock.patch.object(lead_alerts.sms, "configured", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(lead_alerts.sms, "send")
        self.send = p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(lead_alerts.estimates, "email_ready", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def lead(self, **kw):
        return Prospect.objects.create(name="Ann Lee", phone="501-555-0101", city="Conway", interest="insurance", assigned_to=self.rep, **kw)

    def test_instant_alert_to_assignee_and_watcher(self):
        p = self.lead()
        self.assertTrue(lead_alerts.mark(p, at(10)))
        self.assertEqual(self.send.call_count, 2)                      # rep text + boss text
        self.assertEqual(len(mail.outbox), 1)                          # only the rep has an email
        self.assertIn("Ann Lee", mail.outbox[0].subject)
        p.refresh_from_db()
        self.assertIsNotNone(p.alerted_at)
        self.assertFalse(p.alert_pending)

    def test_night_is_held_until_morning(self):
        p = self.lead()
        self.assertFalse(lead_alerts.mark(p, at(23)))
        self.assertEqual(self.send.call_count, 0)
        r = lead_alerts.run_auto(at(23))
        self.assertEqual(r["alerts"], 0)
        p.refresh_from_db()
        self.assertTrue(p.alert_pending)
        Prospect.objects.filter(pk=p.pk).update(created_at=at(23, 14))
        r = lead_alerts.run_auto(at(7, 15))
        self.assertEqual(r["alerts"], 1)

    def test_off_means_nothing(self):
        s = LeadAlertSettings.current()
        s.enabled = False
        s.save()
        p = self.lead()
        self.assertFalse(lead_alerts.mark(p, at(10)))
        self.assertEqual(self.send.call_count, 0)
        self.assertFalse(Prospect.objects.get(pk=p.pk).alert_pending)

    def test_nudge_once_and_stops_when_called(self):
        p = self.lead()
        lead_alerts.mark(p, at(10))
        self.send.reset_mock()
        self.assertEqual(lead_alerts.run_auto(at(10) + timedelta(minutes=10))["nudges"], 0)
        r = lead_alerts.run_auto(at(11))
        self.assertEqual(r["nudges"], 1)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(lead_alerts.run_auto(at(12))["nudges"], 0)    # only once
        q = self.lead()
        lead_alerts.mark(q, at(10))
        Prospect.objects.filter(pk=q.pk).update(first_contact_at=at(10, 15))
        self.send.reset_mock()
        Prospect.objects.filter(pk=p.pk).update(nudged_at=at(11))
        self.assertEqual(lead_alerts.run_auto(at(13))["nudges"], 0)    # q was called

    def test_form_triggers_alert_and_failure_does_not_break_it(self):
        with mock.patch.object(lead_alerts, "send_pending", side_effect=RuntimeError("boom")):
            p = Prospect.objects.create(name="X", phone="501-555-0150")
            self.assertFalse(lead_alerts.mark(p, at(10)))
        self.assertTrue(Prospect.objects.get(pk=p.pk).alert_pending)

    def test_waiting_and_import_never_alerts(self):
        p = self.lead()
        lead_alerts.mark(p, at(10))
        Prospect.objects.filter(pk=p.pk).update(created_at=timezone.now() - timedelta(minutes=30))
        self.assertEqual(lead_alerts.waiting()[0], 1)
        from core import lead_import
        items = [{"status": "new", "data": {"name": "Imp", "phone": "501-555-0188", "email": "", "address": "", "city": "", "state": "", "zip_code": "",
                                            "source": "", "interest": "", "notes": "", "assigned_to": None, "follow_up_on": None}}]
        lead_import.commit(items, "test")
        self.assertFalse(Prospect.objects.get(name="Imp").alert_pending)

    def test_page(self):
        r = self.client.get(reverse("lead_alerts"))
        self.assertContains(r, "lead-alerts")
        self.client.post(reverse("lead_alerts"), {"enabled": "on", "by_text": "on", "nudge_minutes": "15", "watchers": [self.rep.pk]})
        s = LeadAlertSettings.current()
        self.assertEqual((s.enabled, s.by_text, s.by_email, s.nudge_minutes), (True, True, False, 15))
        self.assertEqual(list(s.watchers.values_list("pk", flat=True)), [self.rep.pk])
        self.client.force_login(self.limited_user("view_prospect"))
        self.assertEqual(self.client.get(reverse("lead_alerts")).status_code, 403)

    def test_public_form_alerts(self):
        res = leads.request_estimate("Cy Dee", "501-555-0166", "", "1 Oak", "Conway", "72032", "retail", "need a roof", False, "1.2.3.4", "", now=at(10))
        p = res["prospect"]
        p.refresh_from_db()
        self.assertIsNotNone(p.alerted_at)
        self.assertEqual(self.send.call_count, 1)                       # unassigned: only the watcher
