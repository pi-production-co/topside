"""Tests (r401): a new booking texts the customer once asking them to agree to texts; a YES reply is recorded; STOP always wins."""
from django.urls import reverse
from django.utils import timezone

from core import reminders, text_ask, texting
from core.models import Contact, ScheduleEntry, TextMessage

from .common import ReminderBase


class Ask(ReminderBase):
    def setUp(self):
        super().setUp()
        self.brand(ask_text_consent=True)
        self.hayes.refresh_from_db()                                   # the phone was set with update()
        self.contact = self.hayes.primary_contact

    def booked(self, **kw):
        e = self.visit(hours_from_now=40, **kw)
        return e, text_ask.ask(e)

    def fresh(self):
        return Contact.objects.get(pk=self.contact.pk)

    def test_asks_once(self):
        e, got = self.booked()
        self.assertEqual(got, "sent")
        self.assertEqual(self.post.call_count, 1)
        body = TextMessage.objects.get(direction="out").body
        self.assertIn("Reply YES", body)
        self.assertIn("STOP", body)
        self.assertIsNotNone(self.fresh().sms_ask_sent_at)
        _, again = self.booked()
        self.assertEqual(again, "")
        self.assertEqual(self.post.call_count, 1)

    def test_off_by_default(self):
        self.brand(ask_text_consent=False)
        self.assertEqual(self.booked()[1], "")
        self.post.assert_not_called()

    def test_never_asks_who_said_stop_or_already_agreed(self):
        Contact.objects.filter(pk=self.contact.pk).update(sms_opt_out=True)
        self.assertEqual(self.booked()[1], "")
        Contact.objects.filter(pk=self.contact.pk).update(sms_opt_out=False, sms_consent_at=timezone.now())
        self.assertEqual(self.booked()[1], "")
        self.post.assert_not_called()

    def test_stop_texted_earlier_blocks_the_ask(self):
        texting.ingest("(501) 555-0123", "STOP", "SMin1")
        self.assertEqual(self.booked()[1], "")
        self.post.assert_not_called()

    def test_yes_reply_records_agreement_and_reminders_follow(self):
        e, _ = self.booked()
        texting.ingest("(501) 555-0123", "Yes!", "SMin2")
        c = self.fresh()
        self.assertIsNotNone(c.sms_consent_at)
        self.assertEqual(c.sms_consent_how, "reply")
        self.assertEqual(self.post.call_count, 2)                     # the ask, then the confirmation
        self.brand(texts_need_consent=True)
        self.assertEqual(reminders.text_consent.consent_block(c, self.brand()), "")

    def test_yes_without_being_asked_changes_nothing(self):
        texting.ingest("(501) 555-0123", "yes", "SMin3")
        self.assertIsNone(self.fresh().sms_consent_at)

    def test_stop_after_the_ask(self):
        self.booked()
        texting.ingest("(501) 555-0123", "stop", "SMin4")
        texting.ingest("(501) 555-0123", "y", "SMin5")
        c = self.fresh()
        self.assertTrue(c.sms_opt_out)
        self.assertIsNone(c.sms_consent_at)

    def test_a_failed_send_still_counts_as_asked(self):
        from core import sms
        self.post.side_effect = sms.SmsError("nope", code=sms.OPTED_OUT_CODE)
        self.assertEqual(self.booked()[1], "failed")
        c = self.fresh()
        self.assertIsNotNone(c.sms_ask_sent_at)
        self.assertTrue(c.sms_opt_out)


class BookingForm(ReminderBase):
    def test_booking_form_sends_the_ask_and_says_so(self):
        self.brand(ask_text_consent=True)
        start = timezone.localtime(self.now) + timezone.timedelta(days=2)
        data = {"job": self.hayes.pk, "kind": "install", "assigned_crew": self.crew.pk,
                "starts_at_0": start.strftime("%Y-%m-%d"), "starts_at_1": "07:00", "ends_at_0": start.strftime("%Y-%m-%d"), "ends_at_1": "15:00",
                "notes": "", "_save": "Save"}
        r = self.client.post(reverse("admin:core_scheduleentry_add"), data, follow=True)
        self.assertEqual(ScheduleEntry.objects.filter(job=self.hayes).count(), 1, r.context and r.context.get("errors"))
        self.assertContains(r, "asking them to reply YES")
        self.assertEqual(self.post.call_count, 1)

    def test_switch_is_on_branding(self):
        self.assertContains(self.client.get(reverse("admin:core_brandsettings_change", args=[self.brand().pk])), "Ask customers to agree to texts")
