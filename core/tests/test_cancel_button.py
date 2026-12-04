"""Tests: every record form, new or existing, has a Cancel button that goes back without saving (r147, r392)."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from core.models import Contact, Prospect


class CancelButtonTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@x.com", "pw"))

    def test_add_forms_have_cancel_that_leads_to_the_list(self):
        for name in ("core_contact", "core_job", "core_estimate", "core_scheduleentry", "core_property"):
            r = self.client.get(reverse(f"admin:{name}_add"))
            self.assertEqual(r.status_code, 200, name)
            self.assertContains(r, "js-cancel", msg_prefix=name)
            self.assertContains(r, "Cancel", msg_prefix=name)
            self.assertContains(r, reverse(f"admin:{name}_changelist"), msg_prefix=name)

    def test_the_other_save_buttons_are_still_there(self):
        r = self.client.get(reverse("admin:core_contact_add"))
        for label in ("Save", "Save and add another"):
            self.assertContains(r, label)

    def test_no_save_and_continue_editing(self):
        """r396: the office found it confusing, so it is gone from every form, new or existing."""
        c = Contact.objects.create(name="Pat Smith")
        for url in (reverse("admin:core_contact_add"), reverse("admin:core_contact_change", args=[c.pk]), reverse("admin:core_job_add"), reverse("admin:core_scheduleentry_add")):
            r = self.client.get(url)
            self.assertNotContains(r, "Save and continue editing", msg_prefix=url)
            self.assertNotContains(r, 'name="_continue"', msg_prefix=url)

    def test_edit_customer_and_edit_prospect_have_cancel(self):
        c = Contact.objects.create(name="Pat Smith")
        p = Prospect.objects.create(name="Acme Warehouse")
        for url, lst in ((reverse("admin:core_contact_change", args=[c.pk]), "admin:core_contact_changelist"),
                         (reverse("admin:core_prospect_change", args=[p.pk]), "admin:core_prospect_changelist")):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertContains(r, "js-cancel", msg_prefix=url)
            self.assertContains(r, reverse(lst), msg_prefix=url)

    def test_cancel_goes_back_to_the_page_the_form_was_opened_from(self):
        c = Contact.objects.create(name="Pat Smith")
        back = reverse("admin:core_prospect_changelist") + "?status=new"
        r = self.client.get(reverse("admin:core_contact_change", args=[c.pk]), HTTP_REFERER="http://testserver" + back)
        self.assertContains(r, f'href="{back}"'.replace("&", "&amp;"))

    def test_popup_forms_are_left_alone(self):
        r = self.client.get(reverse("admin:core_contact_add") + "?_popup=1")
        self.assertNotContains(r, "js-cancel")
