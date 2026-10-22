"""Tests: the public text sign-up page, consent records, and 'only text customers who agreed'."""
# ruff: noqa
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .. import reminders, reviews, sms, text_consent
from ..models import BrandSettings, Contact, TextSignup
from .common import ReminderBase, ReviewBase


class SignupTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def post(self, **kw):
        data = {"name": "Pat Lee", "phone": "(501) 555-0188", "consent": "1", **kw}
        return self.client.post(reverse("texts_signup"), data, REMOTE_ADDR="10.0.0.9")

    def test_page_is_public_and_shows_the_consent_wording(self):
        r = self.client.get("/texts/")
        self.assertContains(r, "Reply STOP to opt out")
        self.assertContains(r, 'name="consent"')

    def test_new_number_creates_a_contact_with_the_agreement_recorded(self):
        r = self.post()
        self.assertContains(r, "texts-done")
        c = Contact.objects.get(name="Pat Lee")
        self.assertEqual((c.sms_consent_how, c.source, c.preferred_contact), ("web", "Text sign-up page", "sms"))
        self.assertIsNotNone(c.sms_consent_at)
        row = TextSignup.objects.get()
        self.assertEqual((row.phone, row.ip_address, row.contact_id), ("+15015550188", "10.0.0.9", c.pk))
        self.assertIn("Reply STOP", row.consent_text)

    def test_existing_customer_is_matched_by_phone_whatever_the_format(self):
        c = Contact.objects.create(name="Chris Old", phone="501-555-0188", preferred_contact="call")
        self.post()
        c.refresh_from_db()
        self.assertEqual((c.sms_consent_how, c.preferred_contact, c.name), ("web", "sms", "Chris Old"))
        self.assertEqual(Contact.objects.count(), 1)

    def test_texts_are_optional_the_form_works_without_the_box_or_a_phone(self):
        r = self.post(consent="", phone="", email="pat@example.com")
        self.assertContains(r, "texts-done")
        c = Contact.objects.get(name="Pat Lee")
        self.assertEqual((c.email, c.sms_consent_at, c.source), ("pat@example.com", None, "Website contact form"))
        self.assertEqual(TextSignup.objects.count(), 0)
        self.assertNotContains(r, "also get appointment reminders")

    def test_phone_without_the_box_saves_the_contact_but_no_consent(self):
        self.assertContains(self.post(consent=""), "texts-done")
        c = Contact.objects.get(name="Pat Lee")
        self.assertIsNone(c.sms_consent_at)
        self.assertEqual(TextSignup.objects.count(), 0)

    def test_page_has_nothing_required_but_the_name(self):
        html = self.client.get("/texts/").content.decode()
        self.assertEqual(html.count(" required"), 1)
        self.assertIn("Text messages are optional", html)
        import re
        box = re.search(r"<input[^>]*name=\"consent\"[^>]*>", html).group(0)
        self.assertNotIn("required", box)
        self.assertNotIn("checked", box)

    def test_checks_on_what_was_typed(self):
        self.assertContains(self.post(consent="1", phone="12"), "mobile number")
        self.assertContains(self.post(consent="", phone="", email=""), "email address or a phone number")
        self.assertContains(self.post(consent="", phone="", email="nope"), "look right")
        self.assertContains(self.post(name=""), "enter your name")
        self.assertEqual(Contact.objects.count(), 0)

    def test_ticking_the_box_with_an_email_adds_it_to_the_contact(self):
        self.post(email="pat@example.com")
        self.assertEqual(Contact.objects.get(name="Pat Lee").email, "pat@example.com")

    def test_robots_filling_the_hidden_box_are_ignored_quietly(self):
        r = self.post(website="http://spam")
        self.assertContains(r, "texts-done")
        self.assertEqual((Contact.objects.count(), TextSignup.objects.count()), (0, 0))

    def test_one_connection_cannot_sign_up_endlessly(self):
        for n in range(text_consent.IP_LIMIT_PER_HOUR):
            self.post(phone=f"(501) 555-01{n:02d}")
        self.assertContains(self.post(phone="(501) 555-0999"), "a lot of")

    def test_confirmation_is_sent_once_a_day_per_number(self):
        with mock.patch.object(sms, "configured", return_value=True), mock.patch.object(sms, "send", return_value="SM1") as send:
            self.post()
            self.post()
        self.assertEqual(send.call_count, 1)
        self.assertEqual(list(TextSignup.objects.order_by("created_at").values_list("confirmation", flat=True)), ["sent", "already_sent"])
        self.assertIn("Reply STOP", send.call_args[0][1])

    def test_a_signup_clears_an_old_stop_once_twilio_accepts_the_text(self):
        c = Contact.objects.create(name="Stopped", phone="501-555-0188", sms_opt_out=True)
        with mock.patch.object(sms, "configured", return_value=True), mock.patch.object(sms, "send", return_value="SM1"):
            self.post()
        c.refresh_from_db()
        self.assertFalse(c.sms_opt_out)

    def test_a_number_twilio_still_blocks_stays_opted_out(self):
        c = Contact.objects.create(name="Stopped", phone="501-555-0188", sms_opt_out=True)
        with mock.patch.object(sms, "configured", return_value=True), mock.patch.object(sms, "send", side_effect=sms.SmsError("blocked", sms.OPTED_OUT_CODE)):
            r = self.post()
        c.refresh_from_db()
        self.assertTrue(c.sms_opt_out)
        self.assertContains(r, "texts-done")
        self.assertEqual(TextSignup.objects.get().confirmation, "blocked")

    def test_privacy_policy_covers_text_messages(self):
        r = self.client.get("/privacy/")
        self.assertContains(r, "Reply STOP")
        self.assertContains(r, "third parties")
        self.assertContains(r, "No mobile information will be shared with third parties or affiliates for marketing or promotional purposes")
        self.assertContains(r, "will not be shared with any third parties")

    def test_terms_have_text_program_terms(self):
        r = self.client.get("/terms/")
        for bit in ("Text message program terms", "Message frequency varies", "Message and data rates may apply", "reply STOP", "reply HELP", "not a condition of any purchase", 'href="/privacy/"'):
            self.assertContains(r, bit)


class RuleTests(ReminderBase):
    def test_rule_only_applies_when_switched_on(self):
        c = Contact.objects.create(name="No Yes", phone="5015550101")
        self.assertEqual(text_consent.consent_block(c, self.brand(texts_need_consent=False)), "")
        self.assertIn("has not agreed", text_consent.consent_block(c, self.brand(texts_need_consent=True)))
        c.sms_consent_at = timezone.now()
        self.assertEqual(text_consent.consent_block(c, self.brand(texts_need_consent=True)), "")

    def test_visit_reminder_is_skipped_and_refused_for_someone_who_never_agreed(self):
        self.brand(texts_need_consent=True)
        v = self.visit()
        row = [r for r in reminders.plan(now=self.now, days=2) if r["entry"].pk == v.pk][0]
        self.assertEqual((row["state"], row["why"]), ("skip", "Has not agreed to get texts yet"))
        with self.assertRaises(sms.SmsError):
            reminders.send_one(v.pk, now=self.now)
        self.assertFalse(self.post.called)

    def test_visit_reminder_goes_once_they_have_agreed(self):
        self.brand(texts_need_consent=True)
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(sms_consent_at=timezone.now(), sms_consent_how="verbal")
        v = self.visit()
        reminders.send_one(v.pk, now=self.now)
        self.assertTrue(self.post.called)

    def test_with_the_switch_off_nothing_changes(self):
        self.brand(texts_need_consent=False)
        v = self.visit()
        reminders.send_one(v.pk, now=self.now)
        self.assertTrue(self.post.called)


class ReviewRuleTests(ReviewBase):
    def test_review_text_from_the_app_is_refused_without_consent(self):
        BrandSettings.objects.filter(pk=1).update(texts_need_consent=True)
        Contact.objects.filter(pk=self.job.primary_contact_id).update(phone="5015550123", sms_consent_at=None)
        d = self.act("send_text")
        self.assertFalse(d["ok"])
        self.assertIn("has not agreed", d["error"])


class SenderNameTests(TestCase):
    def test_page_wording_and_confirmation_name_the_sender_on_behalf_of_the_company(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"company_name": "Summit Roofing", "text_sender_name": "Topside CRM"})
        r = self.client.get("/texts/")
        self.assertContains(r, "Topside CRM on behalf of Summit Roofing")
        self.assertContains(r, "Texts are sent by Topside CRM on behalf of Summit Roofing")
        with mock.patch.object(sms, "configured", return_value=True), mock.patch.object(sms, "send", return_value="SM1") as send:
            self.client.post("/texts/", {"name": "Pat", "phone": "(501) 555-0150", "consent": "1"}, REMOTE_ADDR="10.1.1.1")
        self.assertTrue(send.call_args[0][1].startswith("Topside CRM for Summit Roofing: You're signed up"))
        self.assertIn("Topside CRM on behalf of Summit Roofing", TextSignup.objects.get().consent_text)
        self.assertContains(self.client.get("/privacy/"), "by Topside CRM on behalf of Summit Roofing")

    def test_no_sender_name_means_just_the_company(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"company_name": "Summit Roofing", "text_sender_name": ""})
        r = self.client.get("/texts/")
        self.assertNotContains(r, "on behalf of")
        self.assertEqual(text_consent.confirmation_text("Summit Roofing", "").split(":")[0], "Summit Roofing")
