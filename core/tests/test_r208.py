"""Tests: Phase B, messages to the customer when a job enters a stage."""
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import sms, stage_messages
from ..models import BrandSettings, Communication, Contact, Job, JobStageHistory, StageDefinition, StageMessage, StageMessageSent
from .common import PhotoBase


class Base(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("r208boss", "b@x.com", "pw")
        stages = list(StageDefinition.objects.exclude(applies_to="insurance").order_by("sort_order"))
        self.a, self.b = stages[0], stages[1]
        self.job = self.job1
        self.contact = self.job.primary_contact
        Contact.objects.filter(pk=self.contact.pk).update(phone="(501) 555-0142", email="pat@example.com", name="Pat Jones", sms_opt_out=False)
        self.contact.refresh_from_db()
        self.sm = StageMessage.objects.create(stage=self.b, enabled=True, send_text=True, send_email=False)
        self.texts = []
        self.env = mock.patch.dict("os.environ", {"TWILIO_ACCOUNT_SID": "AC1", "TWILIO_AUTH_TOKEN": "t", "TWILIO_FROM": "+15005550006"})
        self.env.start()
        self.addCleanup(self.env.stop)
        p = mock.patch.object(sms, "send", side_effect=lambda to, body: self.texts.append((to, body)) or "SM1")
        p.start()
        self.addCleanup(p.stop)

    def move(self, to=None, frm=None):
        h = JobStageHistory.objects.create(job=self.job, from_stage=frm or self.a, to_stage=to or self.b)
        return stage_messages.on_stage_change(h.pk)


class SendTests(Base):
    def test_text_goes_out_with_the_words_filled_in_and_is_logged(self):
        res = self.move()
        self.assertEqual([r.ok for r in res], [True])
        self.assertEqual(len(self.texts), 1)
        to, body = self.texts[0]
        self.assertIn("Hi Pat,", body)
        self.assertIn(self.b.label, body)
        self.assertNotIn("{", body)
        self.assertTrue(Communication.objects.filter(job=self.job, channel="sms", direction="out").exists())
        self.assertTrue(StageMessageSent.objects.get().ok)

    def test_off_by_default_and_when_not_enabled(self):
        StageMessage.objects.update(enabled=False)
        self.assertEqual(self.move(), [])
        self.assertEqual(self.texts, [])
        self.assertEqual(self.move(to=self.a, frm=self.b), [])               # a stage with no message at all

    def test_new_job_entering_its_first_stage_is_not_a_change(self):
        h = JobStageHistory.objects.create(job=self.job, to_stage=self.b)
        self.assertEqual(stage_messages.on_stage_change(h.pk), [])

    def test_same_job_is_not_told_twice_for_the_same_stage(self):
        self.move()
        self.move(frm=self.b, to=self.b)
        self.move()
        self.assertEqual(len(self.texts), 1)

    def test_do_not_text_and_missing_consent_and_bad_number_and_not_set_up_are_skipped_with_a_reason(self):
        Contact.objects.filter(pk=self.contact.pk).update(sms_opt_out=True)
        self.assertIn("Do not text", self.move()[0].note)
        Contact.objects.filter(pk=self.contact.pk).update(sms_opt_out=False)
        BrandSettings.objects.update_or_create(pk=1, defaults={"texts_need_consent": True})
        self.assertIn("not agreed", self.move()[0].note)
        BrandSettings.objects.update(texts_need_consent=False)
        Contact.objects.filter(pk=self.contact.pk).update(phone="123")
        self.assertIn("no usable mobile", self.move()[0].note)
        Contact.objects.filter(pk=self.contact.pk).update(phone="(501) 555-0142")
        with mock.patch.dict("os.environ", {"TWILIO_AUTH_TOKEN": ""}):
            self.assertIn("not set up", self.move()[0].note)
        self.assertEqual(self.texts, [])
        self.assertFalse(StageMessageSent.objects.filter(ok=True).exists())
        self.assertEqual(self.move()[0].ok, True)                              # skipped attempts do not block a later real send

    def test_a_failed_text_is_recorded_and_a_stop_reply_marks_the_contact(self):
        with mock.patch.object(sms, "send", side_effect=sms.SmsError("Twilio is down")):
            self.assertIn("Failed: Twilio is down", self.move()[0].note)
        with mock.patch.object(sms, "send", side_effect=sms.SmsError("blocked", sms.OPTED_OUT_CODE)):
            self.move()
        self.contact.refresh_from_db()
        self.assertTrue(self.contact.sms_opt_out)

    def test_email_goes_only_when_ready_and_the_customer_has_an_address(self):
        StageMessage.objects.update(send_text=False, send_email=True)
        with mock.patch("core.estimates.email_ready", return_value=False):
            self.assertIn("email is not set up", self.move()[0].note)
        with mock.patch("core.estimates.email_ready", return_value=True), override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            res = self.move()
            Contact.objects.filter(pk=self.contact.pk).update(email="")
            res2 = self.move(frm=self.b, to=self.b)
        self.assertTrue(res[0].ok)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["pat@example.com"])
        self.assertIn("Hi Pat", mail.outbox[0].body)
        self.assertEqual(res2, [])                                              # already sent for this stage

    def test_empty_wording_and_odd_braces_are_safe(self):
        StageMessage.objects.update(text_body="{first_name} {unknown} {0} {__class__}")
        self.move()
        self.assertEqual(self.texts[0][1], "Pat {unknown} {0} {__class__}")
        self.texts.clear()
        StageMessageSent.objects.all().delete()
        StageMessage.objects.update(text_body="  ")
        self.assertIn("wording is empty", self.move()[0].note)

    def test_a_problem_inside_never_raises(self):
        with mock.patch.object(stage_messages, "_text", side_effect=RuntimeError("boom")):
            self.assertEqual(self.move(), [])


class WiringTests(Base):
    def test_moving_a_job_on_the_board_sends_after_the_move_is_saved(self):
        from .. import pipeline as pl
        Job.objects.filter(pk=self.job.pk).update(stage=self.a)
        with self.captureOnCommitCallbacks(execute=True):
            pl.move_job(Job.objects.get(pk=self.job.pk), self.b.pk, self.boss)
        self.assertEqual(len(self.texts), 1)

    def test_a_blocked_move_sends_nothing(self):
        from .. import pipeline as pl
        with mock.patch("core.checklists.blocker_message", return_value="A checklist is not finished."):
            Job.objects.filter(pk=self.job.pk).update(stage=self.a)
            with self.assertRaises(pl.PipelineError):
                with self.captureOnCommitCallbacks(execute=True):
                    pl.move_job(Job.objects.get(pk=self.job.pk), self.b.pk, self.boss)
        self.assertEqual(self.texts, [])


class AdminTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)

    def test_pages_open_and_show_a_sample(self):
        r = self.client.get(reverse("admin:core_stagemessage_change", args=[self.sm.pk]))
        self.assertContains(r, "Hi Pat,")
        self.assertContains(r, "Nothing is sent until you tick")
        self.assertEqual(self.client.get(reverse("admin:core_stagemessage_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:core_stagemessagesent_changelist")).status_code, 200)

    def test_log_is_read_only(self):
        self.assertEqual(self.client.get(reverse("admin:core_stagemessagesent_add")).status_code, 403)

    def test_office_can_look_but_not_change(self):
        from ..roles import ROLE_TABLE
        self.assertEqual(ROLE_TABLE["office"]["stagemessage"], "v")
        self.assertEqual(ROLE_TABLE["owner"]["stagemessage"], "vacd")
