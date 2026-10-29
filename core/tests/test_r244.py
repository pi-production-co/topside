"""Tests: two-way texting (core/texting.py, core/text_views.py), with Twilio faked."""
import os
from datetime import timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from .. import calls, sms, texting
from ..models import CallSettings, Communication, Contact, Job, Prospect, TextMessage
from .common import DashboardBase

ENV = {"TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "tok", "TWILIO_FROM": "+15015550100"}


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        s = CallSettings.current()
        s.texting = True
        s.save()
        self.p = Prospect.objects.create(name="Pat Lee", phone="501-555-0101", follow_up_on=None)
        self.post = mock.patch.object(sms, "_post", return_value={"sid": "SM1"})
        self.post_mock = self.post.start()
        self.addCleanup(self.post.stop)
        self.client.force_login(self.boss)

    def hook(self, **fields):
        data = {"From": "+15015550101", "Body": "hello", "MessageSid": "SMx", **fields}
        url = "http://testserver/sms/incoming/"
        return self.client.post("/sms/incoming/", data, HTTP_X_TWILIO_SIGNATURE=calls.signature(url, data))


class Incoming(Base):
    def test_unsigned_refused(self):
        self.assertEqual(self.client.post("/sms/incoming/", {"From": "+15015550101", "Body": "x"}).status_code, 403)
        self.assertEqual(TextMessage.objects.count(), 0)

    def test_get_refused(self):
        self.assertEqual(self.client.get("/sms/incoming/").status_code, 405)

    def test_signed_text_stored_and_empty_reply(self):
        r = self.hook(Body="Can you come Thursday?")
        self.assertEqual(r.status_code, 200)
        self.assertIn("<Response>", r.content.decode())
        t = TextMessage.objects.get()
        self.assertEqual((t.direction, t.phone, t.prospect_id, t.seen), ("in", "+15015550101", self.p.pk, False))

    def test_repeat_sid_ignored(self):
        self.hook()
        self.hook()
        self.assertEqual(TextMessage.objects.count(), 1)

    def test_lead_reply_stops_sequence_and_queues_call(self):
        self.hook()
        self.p.refresh_from_db()
        self.assertTrue(self.p.sequence_stopped)
        self.assertEqual(self.p.follow_up_on, timezone.localdate())

    def test_customer_text_logged_on_job(self):
        c = Contact.objects.create(name="Sam Roe", phone="501-555-0102")
        j = self.job("lead", "Roe roof", "1 Main")
        j.primary_contact = c
        j.save()
        texting.ingest("+15015550102", "Door is unlocked")
        t = TextMessage.objects.get()
        self.assertEqual((t.contact_id, t.job_id), (c.pk, j.pk))
        self.assertTrue(Communication.objects.filter(job=j, channel="sms", direction="in").exists())

    def test_picture_noted(self):
        texting.ingest("+15015550101", "", "SM2", 2)
        self.assertIn("2 pictures", TextMessage.objects.get().body)

    def test_unknown_number_kept(self):
        texting.ingest("+15015559999", "wrong number?")
        t = TextMessage.objects.get()
        self.assertIsNone(t.prospect_id)

    def test_bad_number_dropped(self):
        self.assertIsNone(texting.ingest("garbage", "hi"))

    def test_unknown_flood_stops_creating_nothing_but_keeps(self):
        for i in range(12):
            texting.ingest("+15015559998", "spam", f"SMf{i}")
        self.assertEqual(TextMessage.objects.count(), 12)


class OptOut(Base):
    def test_stop_marks_lead_and_contact(self):
        c = Contact.objects.create(name="Pat Lee C", phone="(501) 555-0101")
        self.hook(Body="STOP")
        self.p.refresh_from_db(); c.refresh_from_db()
        self.assertTrue(self.p.sms_opt_out)
        self.assertTrue(c.sms_opt_out)
        self.assertTrue(TextMessage.objects.get().seen)

    def test_stop_with_punctuation(self):
        texting.ingest("+15015550101", " Stop. ")
        self.p.refresh_from_db()
        self.assertTrue(self.p.sms_opt_out)

    def test_start_lifts_only_after_stop(self):
        texting.ingest("+15015550101", "stop")
        texting.ingest("+15015550101", "START", "SMs")
        self.p.refresh_from_db()
        self.assertFalse(self.p.sms_opt_out)

    def test_cannot_send_after_stop(self):
        texting.ingest("+15015550101", "stop")
        with self.assertRaises(texting.TextError):
            texting.send(self.boss, "+15015550101", "hi")
        self.post_mock.assert_not_called()


class Sending(Base):
    def test_reply_within_window_sent(self):
        texting.ingest("+15015550101", "hi")
        rec = texting.send(self.boss, "+15015550101", "We can come Thursday.")
        self.assertEqual((rec.status, rec.sid, rec.prospect_id), ("sent", "SM1", self.p.pk))
        self.p.refresh_from_db()
        self.assertIsNotNone(self.p.first_contact_at)
        self.assertFalse(TextMessage.objects.filter(direction="in", seen=False).exists())

    def test_off_blocks(self):
        s = CallSettings.current(); s.texting = False; s.save()
        with self.assertRaises(texting.TextError):
            texting.send(self.boss, "+15015550101", "hi")

    def test_empty_and_long(self):
        texting.ingest("+15015550101", "hi")
        for body in ("  ", "x" * 1001):
            with self.assertRaises(texting.TextError):
                texting.send(self.boss, "+15015550101", body)

    def test_consent_needed_when_required(self):
        from ..models import BrandSettings
        b = BrandSettings.objects.order_by("id").first() or BrandSettings.objects.create()
        b.texts_need_consent = True
        b.save()
        with self.assertRaises(texting.TextError):
            texting.send(self.boss, "+15015550101", "hi")
        texting.ingest("+15015550101", "hi")
        texting.send(self.boss, "+15015550101", "hello")
        TextMessage.objects.all().delete()
        TextMessage.objects.create(direction="in", phone="+15015550101", body="old", created_at=timezone.now() - timedelta(days=40))
        with self.assertRaises(texting.TextError):
            texting.send(self.boss, "+15015550101", "hi")

    def test_contact_consent_allows(self):
        from ..models import BrandSettings
        b = BrandSettings.objects.order_by("id").first() or BrandSettings.objects.create()
        b.texts_need_consent = True
        b.save()
        Contact.objects.create(name="Sam", phone="501-555-0103", sms_consent_at=timezone.now())
        texting.send(self.boss, "+15015550103", "hi")

    def test_job_text_is_communication(self):
        c = Contact.objects.create(name="Sam", phone="501-555-0104")
        j = self.job("lead", "Roof", "2 Main"); j.primary_contact = c; j.save()
        texting.send(self.boss, "+15015550104", "On our way")
        self.assertTrue(Communication.objects.filter(job=j, channel="sms", direction="out", by_staff=True).exists())

    def test_twilio_stop_error_marks_opt_out(self):
        texting.ingest("+15015550101", "hi")
        self.post_mock.side_effect = sms.SmsError("blocked", sms.OPTED_OUT_CODE)
        with self.assertRaises(texting.TextError):
            texting.send(self.boss, "+15015550101", "yo")
        self.p.refresh_from_db()
        self.assertTrue(self.p.sms_opt_out)

    def test_twilio_failure_recorded(self):
        texting.ingest("+15015550101", "hi")
        self.post_mock.side_effect = sms.SmsError("down")
        with self.assertRaises(texting.TextError):
            texting.send(self.boss, "+15015550101", "yo")
        self.assertEqual(TextMessage.objects.filter(status="failed").count(), 1)


class Pages(Base):
    def test_list_and_thread(self):
        texting.ingest("+15015550101", "Can you come Thursday?")
        r = self.client.get(reverse("texts"))
        self.assertContains(r, "Pat Lee")
        self.assertContains(r, "1 new")
        r = self.client.get(reverse("text_thread", args=["15015550101"]))
        self.assertContains(r, "Can you come Thursday?")
        self.assertEqual(texting.unseen_count(), 0)

    def test_reply_posts(self):
        texting.ingest("+15015550101", "hi")
        r = self.client.post(reverse("text_thread", args=["15015550101"]), {"body": "On it"}, follow=True)
        self.assertContains(r, "Sent.")
        self.assertContains(r, "On it")

    def test_unknown_thread_404(self):
        self.assertEqual(self.client.get(reverse("text_thread", args=["15015550177"])).status_code, 404)

    def test_no_permission(self):
        u = self.limited_user("view_job")
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("texts")).status_code, 403)

    def test_add_lead(self):
        texting.ingest("+15015558888", "hi, roof leak")
        self.client.post(reverse("text_add_lead", args=["15015558888"]), {"name": "New Person"})
        p = Prospect.objects.get(name="New Person")
        self.assertEqual(TextMessage.objects.get().prospect_id, p.pk)

    def test_attention_item(self):
        from .. import attention
        texting.ingest("+15015550101", "hi")
        self.assertEqual(texting.unseen_count(), 1)

    def test_timeline_shows_texts(self):
        from .. import lead_timeline
        texting.ingest("+15015550101", "hi there")
        texting.send(self.boss, "+15015550101", "hello back")
        titles = [e["title"] for e in lead_timeline.build(self.p)]
        self.assertIn("They texted", titles)
        self.assertIn("Texted them", titles)

    def test_settings_checkbox_and_address(self):
        r = self.client.get(reverse("call_settings"))
        self.assertContains(r, "/sms/incoming/")
        self.client.post(reverse("call_settings"), {"enabled": "on", "notice": "n", "retention_months": "12"})
        self.assertFalse(CallSettings.current().texting)
