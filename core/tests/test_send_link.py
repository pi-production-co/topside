"""Tests: sending customer links by email and text, the inspection report link, and phases on My Day (r174)."""
# ruff: noqa
import os
from datetime import timedelta
from unittest import mock

from django.core import mail as djmail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import inspections as ins, myday, send_link as sl, sms, phases as ph, timeline_share
from ..models import BrandSettings, Communication, Employee, Estimate, Invoice, JobChecklist, JobPhase
from .common import PhotoBase

MAIL = override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")


class SendBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.contact = self.job1.primary_contact
        self.contact.phone, self.contact.email = "(501) 555-0142", "pat@example.com"
        self.contact.save()
        self.phase = JobPhase.objects.create(job=self.job1, name="Tear-off", start_on=timezone.localdate(), end_on=timezone.localdate())
        self.t = sl.target("timeline", self.job1.pk)
        for p in (mock.patch("core.estimates.email_ready", return_value=True), mock.patch("core.sms.configured", return_value=True)):
            p.start()
            self.addCleanup(p.stop)


class TargetAndWordsTests(SendBase):
    def test_targets(self):
        cl = JobChecklist.objects.create(job=self.job1, name="Ops")
        insp = ins.start(self.job1, self.office)
        est = Estimate.objects.create(job=self.job1, version=1)
        inv = Invoice.objects.create(job=self.job1, status="draft")
        for kind, obj in (("timeline", self.job1), ("checklist", cl), ("inspection", insp), ("estimate", est), ("invoice", inv)):
            t = sl.target(kind, obj.pk)
            self.assertEqual((t.kind, t.job.pk), (kind, self.job1.pk))
        self.assertIsNone(sl.target("timeline", 99999))
        self.assertIsNone(sl.target("nope", 1))

    def test_default_words(self):
        first = self.contact.name.split(" ")[0]
        email = sl.default_message(self.t, "email")
        self.assertIn(f"Hi {first},", email)
        self.assertIn(self.job1.site.address, email)
        text = sl.default_message(self.t, "sms")
        self.assertTrue(text.startswith("Topside") or ":" in text[:60])
        self.assertTrue(text.endswith(":"))
        self.assertIn("Your project timeline from", sl.default_subject(self.t))

    def test_permission_rules(self):
        insp = ins.start(self.job1, self.office)
        self.assertTrue(sl._check_user("timeline", self.job1, self.office))
        self.assertFalse(sl._check_user("timeline", self.job1, self.al_user))
        self.assertFalse(sl._check_user("timeline", self.job1, self.dispatch))
        self.assertTrue(sl._check_user("inspection", insp, self.al_user))          # crew on a visit may send an inspection report
        self.assertFalse(sl._check_user("inspection", insp, self.cy_user))
        self.assertFalse(sl._check_user("invoice", Invoice.objects.create(job=self.job1), self.dispatch))


class EmailTests(SendBase):
    @MAIL
    def test_email_sent_logged_and_link_made(self):
        link = sl.send_email(self.t, "pat@example.com", "", "", None)
        self.job1.refresh_from_db()
        self.assertEqual(link, reverse("timeline_public", args=[self.job1.timeline_token]))
        m = djmail.outbox[0]
        self.assertEqual(m.to, ["pat@example.com"])
        self.assertIn(link, m.body)
        self.assertIn("Open the project timeline", m.alternatives[0][0])
        c = Communication.objects.get()
        self.assertEqual((c.channel, c.direction, c.job, c.contact), ("email", "out", self.job1, self.contact))
        self.assertIn("pat@example.com", c.body)

    @MAIL
    def test_bad_address_and_not_set_up(self):
        with self.assertRaisesMessage(sl.SendLinkError, "email address"):
            sl.send_email(self.t, "nope", "", "", None)
        with mock.patch("core.estimates.email_ready", return_value=False), self.assertRaisesMessage(sl.SendLinkError, "not set up"):
            sl.send_email(self.t, "pat@example.com", "", "", None)
        self.assertEqual((len(djmail.outbox), Communication.objects.count()), (0, 0))

    @MAIL
    def test_mail_failure_changes_nothing(self):
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("down")), self.assertRaisesMessage(sl.SendLinkError, "could not be sent"):
            sl.send_email(self.t, "pat@example.com", "", "", None)
        self.assertEqual(Communication.objects.count(), 0)

    @MAIL
    def test_sending_an_estimate_link_makes_a_draft_live(self):
        est = Estimate.objects.create(job=self.job1, version=1)
        sl.send_email(sl.target("estimate", est.pk), "pat@example.com", "", "", None)
        est.refresh_from_db()
        self.assertEqual(est.status, "sent")
        self.assertTrue(est.share_token)


class TextTests(SendBase):
    def test_text_sent_with_link_and_logged(self):
        with mock.patch("core.sms.send", return_value="SM1") as send:
            link = sl.send_text(self.t, "(501) 555-0142", "", None)
        number, body = send.call_args[0]
        self.assertEqual(number, "+15015550142")
        self.assertTrue(body.endswith(link))
        c = Communication.objects.get()
        self.assertEqual((c.channel, c.direction), ("sms", "out"))

    def test_blocked_cases(self):
        with mock.patch("core.sms.send") as send:
            with mock.patch("core.sms.configured", return_value=False), self.assertRaisesMessage(sl.SendLinkError, "not set up"):
                sl.send_text(self.t, "5015550142", "", None)
            with self.assertRaisesMessage(sl.SendLinkError, "can't receive texts"):
                sl.send_text(self.t, "12", "", None)
            self.contact.sms_opt_out = True
            self.contact.save()
            self.t = sl.target("timeline", self.job1.pk)
            with self.assertRaisesMessage(sl.SendLinkError, "asked not to get texts"):
                sl.send_text(self.t, "5015550142", "", None)
            self.contact.sms_opt_out = False
            self.contact.save()
            b = BrandSettings.objects.first() or BrandSettings()
            b.texts_need_consent = True
            b.save()
            self.t = sl.target("timeline", self.job1.pk)
            with self.assertRaisesMessage(sl.SendLinkError, "has not agreed"):
                sl.send_text(self.t, "5015550142", "", None)
            self.assertFalse(send.called)
        self.assertEqual(Communication.objects.count(), 0)

    def test_provider_error_is_shown_and_nothing_logged(self):
        with mock.patch("core.sms.send", side_effect=sms.SmsError("Could not reach Twilio.")), self.assertRaisesMessage(sl.SendLinkError, "Could not reach Twilio"):
            sl.send_text(self.t, "5015550142", "", None)
        self.assertEqual(Communication.objects.count(), 0)


class ViewTests(SendBase):
    @MAIL
    def test_endpoint_email_and_text(self):
        self.client.force_login(self.office)
        r = self.client.post(reverse("send_link"), {"kind": "timeline", "pk": self.job1.pk, "via": "email", "to": "pat@example.com", "subject": "S", "message": "Hello", "next": "/app/x/"})
        self.assertRedirects(r, "/app/x/", fetch_redirect_response=False)
        self.assertEqual(djmail.outbox[0].subject, "S")
        with mock.patch("core.sms.send", return_value="SM1"):
            r = self.client.post(reverse("send_link"), {"kind": "timeline", "pk": self.job1.pk, "via": "sms", "to": "5015550142", "message": "Hi", "next": "https://evil.example/"})
        self.assertTrue(r["Location"].startswith("/app/"))
        self.assertEqual(Communication.objects.count(), 2)

    def test_endpoint_rules(self):
        url = reverse("send_link")
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.post(url, {"kind": "timeline", "pk": self.job1.pk, "via": "email", "to": "a@b.co"}).status_code, 403)
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {"kind": "timeline", "pk": "99999", "via": "email"}).status_code, 404)
        self.assertEqual(self.client.post(url, {"kind": "bogus", "pk": "1"}).status_code, 404)
        r = self.client.post(url, {"kind": "timeline", "pk": self.job1.pk, "via": "carrier-pigeon"}, follow=True)
        self.assertContains(r, "not understood")

    def test_forms_show_on_the_pages(self):
        self.client.force_login(self.office)
        page = self.client.get(reverse("job_timeline", args=[self.job1.pk]))
        self.assertContains(page, 'id="send-link-timeline"')
        self.assertContains(page, "Email it to")
        with mock.patch("core.sms.configured", return_value=False):
            page = self.client.get(reverse("job_timeline", args=[self.job1.pk]))
            self.assertContains(page, "Texting isn't turned on yet")
        cl = JobChecklist.objects.create(job=self.job1, name="Ops")
        self.assertContains(self.client.get(reverse("checklist_page", args=[cl.pk])), 'id="send-link-checklist"')


class InspectionShareTests(SendBase):
    def setUp(self):
        super().setUp()
        self.insp = ins.start(self.job1, self.office)
        ins.save_area(self.insp.areas.first(), "damaged", "Hail hits")
        ins.save_summary(self.insp, "Replace it.", "")

    def test_link_lifecycle_and_public_page(self):
        self.client.force_login(self.office)
        self.client.post(reverse("inspection_complete", args=[self.insp.pk]))
        self.client.post(reverse("inspection_share", args=[self.insp.pk]), {"action": "on"})
        self.insp.refresh_from_db()
        tok = self.insp.share_token
        self.assertTrue(tok)
        self.assertContains(self.client.get(reverse("inspection_page", args=[self.insp.pk])), f"/n/{tok}/")
        self.client.logout()
        r = self.client.get(reverse("inspection_public", args=[tok]))
        self.assertEqual(r.status_code, 200)
        for text in ("Roof inspection report", "Replace it.", "Hail hits"):
            self.assertContains(r, text)
        self.assertNotContains(r, "Back to the inspection")
        self.assertNotContains(r, "Photo report")
        self.assertContains(r, 'name="robots" content="noindex')
        self.client.force_login(self.office)
        self.client.post(reverse("inspection_share", args=[self.insp.pk]), {"action": "new"})
        self.client.logout()
        self.assertEqual(self.client.get(reverse("inspection_public", args=[tok])).status_code, 404)
        self.client.force_login(self.office)
        self.client.post(reverse("inspection_share", args=[self.insp.pk]), {"action": "off"})
        self.insp.refresh_from_db()
        self.assertIsNone(self.insp.share_token)

    def test_unfinished_report_is_not_public_and_crew_without_visit_cannot_share(self):
        tok = ins.turn_on(self.insp)
        self.client.logout()
        self.assertContains(self.client.get(reverse("inspection_public", args=[tok])), "isn't available", status_code=404)
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.post(reverse("inspection_share", args=[self.insp.pk]), {"action": "on"}).status_code, 403)

    @MAIL
    def test_send_the_report(self):
        self.client.force_login(self.office)
        self.client.post(reverse("inspection_complete", args=[self.insp.pk]))
        self.client.post(reverse("send_link"), {"kind": "inspection", "pk": self.insp.pk, "via": "email", "to": "pat@example.com", "next": "/app/"})
        self.assertEqual(len(djmail.outbox), 1)
        self.insp.refresh_from_db()
        self.assertIn(f"/n/{self.insp.share_token}/", djmail.outbox[0].body)


class MyDayPhaseTests(SendBase):
    def test_assigned_phases_show_on_my_day_and_open_for_crew(self):
        emp = Employee.objects.get(user=self.al_user)
        today = timezone.localdate()
        mine = JobPhase.objects.create(job=self.job1, name="Install membrane", start_on=today, end_on=today + timedelta(days=3))
        soon = JobPhase.objects.create(job=self.job1, name="Flashings", start_on=today + timedelta(days=10), end_on=today + timedelta(days=11))
        JobPhase.objects.create(job=self.job1, name="Later", start_on=today + timedelta(days=40), end_on=today + timedelta(days=41)).crew.add(emp)
        JobPhase.objects.create(job=self.job1, name="Done", start_on=today, end_on=today, percent=100).crew.add(emp)
        JobPhase.objects.create(job=self.job1, name="Not mine", start_on=today, end_on=today)
        mine.crew.add(emp); soon.crew.add(emp)
        day = myday.build_my_day(emp, today)
        self.assertEqual([(p["name"], p["state"]) for p in day.phases], [("Install membrane", "now"), ("Flashings", "soon")])
        self.assertIn("to", day.phases[0]["span"])
        self.client.force_login(self.al_user)
        page = self.client.get(reverse("myday"))
        self.assertContains(page, 'id="md-phases"')
        self.assertContains(page, "Install membrane")
        self.assertNotContains(page, "Not mine")

    def test_assigned_crew_may_open_the_timeline_even_without_a_visit(self):
        emp = Employee.objects.get(user=self.cy_user) if Employee.objects.filter(user=self.cy_user).exists() else Employee.objects.create(name="Cy", role="laborer", user=self.cy_user)
        url = reverse("job_timeline", args=[self.job1.pk])
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.phase.crew.add(emp)
        self.assertEqual(self.client.get(url).status_code, 200)
