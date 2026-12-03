"""Tests (r393): a customer can have other points of contact (accounting, on site, maintenance...), each with their own phone and email."""
from django.urls import reverse

from core.models import ContactPerson

from .common import EstimateBase


class PointsOfContact(EstimateBase):
    def add_people(self):
        ContactPerson.objects.create(contact=self.contact, name="Dana Books", role="Accounting", phone="501-555-0111", email="ap@example.com")
        ContactPerson.objects.create(contact=self.contact, name="Lee Ground", role="On-site contact", phone="501-555-0122", notes="Gate code 4411")

    def test_the_edit_customer_form_has_a_section_for_them_with_role_suggestions(self):
        r = self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk]))
        self.assertContains(r, "Other points of contact")
        self.assertContains(r, 'id="contact-role-list"')
        self.assertContains(r, '<option value="Maintenance manager">', html=False)

    def test_they_are_saved_from_the_form(self):
        url = reverse("admin:core_contact_change", args=[self.contact.pk])
        data = {"name": "Pat Customer", "contact_person": "", "phone": "501-555-0100", "email": "pat@example.com", "preferred_contact": "sms", "source": "", "hcp_id": "",
                "sms_consent_how": "", "people-TOTAL_FORMS": "1", "people-INITIAL_FORMS": "0", "people-MIN_NUM_FORMS": "0", "people-MAX_NUM_FORMS": "1000",
                "people-0-name": "Morgan Fix", "people-0-role": "Maintenance manager", "people-0-phone": "501-555-0133", "people-0-email": "", "people-0-notes": "",
                "properties-TOTAL_FORMS": "0", "properties-INITIAL_FORMS": "0", "properties-MIN_NUM_FORMS": "0", "properties-MAX_NUM_FORMS": "1000"}
        r = self.client.post(url, data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context.get("errors"))
        p = self.contact.people.get()
        self.assertEqual((p.name, p.role, p.phone), ("Morgan Fix", "Maintenance manager", "501-555-0133"))

    def test_the_customer_page_lists_them_with_call_and_text_links(self):
        self.add_people()
        r = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertContains(r, 'id="people-card"')
        self.assertContains(r, "Dana Books")
        self.assertContains(r, ">Accounting</span>", html=False)
        self.assertContains(r, 'href="tel:')
        self.assertContains(r, "Gate code 4411")
        self.assertContains(r, "+ 2 more points of contact")

    def test_no_card_when_there_are_none(self):
        self.assertNotContains(self.client.get(reverse("customer_page", args=[self.contact.pk])), 'id="people-card"')

    def test_the_job_page_shows_them_under_the_customer(self):
        self.add_people()
        r = self.client.get(reverse("job_overview", args=[self.job.pk]))
        self.assertContains(r, "<dt>On-site contact</dt>", html=False)
        self.assertContains(r, "Lee Ground")

    def test_search_finds_a_customer_by_one_of_their_people(self):
        self.add_people()
        r = self.client.get(reverse("admin:core_contact_changelist") + "?q=Dana")
        self.assertContains(r, "Pat Customer")
