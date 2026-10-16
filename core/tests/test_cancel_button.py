"""Tests: every "new ..." form has a Cancel button."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from core.models import Contact, Job, Property, StageDefinition


class CancelButtonTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@x.com", "pw"))

    def test_add_forms_have_cancel_that_leads_to_the_list(self):
        for name in ("core_contact", "core_job", "core_estimate", "core_scheduleentry", "core_property"):
            r = self.client.get(reverse(f"admin:{name}_add"))
            self.assertEqual(r.status_code, 200, name)
            self.assertContains(r, "js-cancel-add", msg_prefix=name)
            self.assertContains(r, "Cancel", msg_prefix=name)
            self.assertContains(r, reverse(f"admin:{name}_changelist"), msg_prefix=name)

    def test_the_other_save_buttons_are_still_there(self):
        r = self.client.get(reverse("admin:core_contact_add"))
        for label in ("Save", "Save and continue editing", "Save and add another"):
            self.assertContains(r, label)

    def test_edit_forms_do_not_get_the_cancel_button(self):
        c = Contact.objects.create(name="Pat Smith")
        r = self.client.get(reverse("admin:core_contact_change", args=[c.pk]))
        self.assertNotContains(r, "js-cancel-add")

    def test_popup_add_forms_are_left_alone(self):
        r = self.client.get(reverse("admin:core_contact_add") + "?_popup=1")
        self.assertNotContains(r, "js-cancel-add")
