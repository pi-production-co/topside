"""Tests (r396): quick fixes from the receptionist's list. New customers prefer a call; new-record forms skip Housecall Pro boxes; phone boxes format themselves."""
from django.contrib.staticfiles import finders
from django.urls import reverse
from django.utils import timezone

from core import reminders as rem
from core.models import Contact, ScheduleEntry

from .common import EstimateBase, ReminderBase


class QuickFixes(EstimateBase):
    def test_a_new_customer_prefers_a_call(self):
        self.assertEqual(Contact.objects.create(name="New Person").preferred_contact, Contact.Channel.CALL)
        r = self.client.get(reverse("admin:core_contact_add"))
        self.assertContains(r, '<option value="call" selected>', html=False)

    def test_new_forms_have_no_housecall_pro_boxes(self):
        for name, field in (("core_contact", "hcp_id"), ("core_job", "hcp_id"), ("core_scheduleentry", "hcp_ref")):
            r = self.client.get(reverse(f"admin:{name}_add"))
            self.assertEqual(r.status_code, 200, name)
            self.assertNotContains(r, f'name="{field}"', msg_prefix=name)
        r = self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk]))
        self.assertContains(r, 'name="hcp_id"')                       # still there on an existing customer

    def test_long_explanations_are_gone(self):
        r = self.client.get(reverse("admin:core_contact_add"))
        self.assertNotContains(r, "Willow Creek Apartments")
        self.assertNotContains(r, "Reminder and review texts go only to customers who agreed")
        r = self.client.get(reverse("admin:core_job_add"))
        self.assertNotContains(r, "Low power lines at the back")
        self.assertNotContains(r, "Save the job first.")

    def test_phone_formatting_script_is_on_every_page(self):
        self.assertTrue(finders.find("core/phone_format.js"))
        self.assertContains(self.client.get(reverse("admin:core_contact_add")), "core/phone_format.js")


class RemindersStillGoOut(ReminderBase):
    def test_someone_who_prefers_a_call_but_agreed_to_texts_still_gets_reminders(self):
        c = self.hayes.primary_contact
        Contact.objects.filter(pk=c.pk).update(preferred_contact="call")
        ScheduleEntry.objects.create(job=self.hayes, kind="install", starts_at=self.now + timezone.timedelta(hours=16), ends_at=self.now + timezone.timedelta(hours=24), assigned_crew=self.crew)
        row = rem.plan(self.now, days=1)[0]
        self.assertEqual((row["state"], row["auto"]), ("ready", False))           # prefers a call and never agreed: sent by hand only
        Contact.objects.filter(pk=c.pk).update(sms_consent_at=timezone.now(), sms_consent_how="verbal")
        row = rem.plan(self.now, days=1)[0]
        self.assertEqual((row["state"], row["auto"]), ("ready", True))            # agreed to texts: reminders go out by themselves
