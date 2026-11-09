"""Tests: giving customers named after a job label (Repair, Home Solutions) their real name back, and the import no longer making them."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.urls import reverse

from .. import hcp_import, label_names
from ..models import Contact, Job, Property
from .common import PipelineTestBase


class LabelNameTests(PipelineTestBase):
    def cust(self, name, person, **kw):
        c = Contact.objects.create(name=name, contact_person=person, **kw)
        return c

    def test_known_label_with_a_contact_person_is_listed(self):
        c = self.cust("Home Solutions", "John Rickert")
        groups = label_names.find()
        self.assertEqual([g["label"] for g in groups], ["Home Solutions"])
        self.assertEqual(groups[0]["rows"], [c])
        self.assertTrue(groups[0]["known"])

    def test_a_shared_name_is_listed_even_when_not_known(self):
        for p in ("A One", "B Two", "C Three"):
            self.cust("Roofing Special", p)
        g = label_names.find()
        self.assertEqual(len(g[0]["rows"]), 3)
        self.assertFalse(g[0]["known"])

    def test_one_or_two_of_an_unknown_name_are_left_alone(self):
        self.cust("Willow Creek Apartments", "Dee Jones")
        self.cust("Willow Creek Apartments", "Sam Jones")
        self.assertEqual(label_names.find(), [])

    def test_no_contact_person_means_not_listed(self):
        self.cust("Repair", "")
        self.assertEqual(label_names.find(), [])

    def test_checked_names_are_skipped(self):
        self.cust("Repair", "Pat Lee", name_reviewed=True)
        self.assertEqual(label_names.find(), [])

    def test_rename_moves_the_person_into_the_name_and_logs(self):
        c = self.cust("Gutters", "Robin Ross")
        calls = []
        n = label_names.rename([c.pk], log=lambda ct, text: calls.append(text))
        c.refresh_from_db()
        self.assertEqual((n, c.name, c.contact_person, c.name_reviewed), (1, "Robin Ross", "", True))
        self.assertIn("Gutters", calls[0])
        self.assertEqual(label_names.find(), [])

    def test_rename_ignores_customers_without_a_person_and_junk_ids(self):
        c = self.cust("Repair", "")
        self.assertEqual(label_names.rename([c.pk, "x"]), 0)
        c.refresh_from_db()
        self.assertEqual(c.name, "Repair")

    def test_import_ignores_a_work_category_company(self):
        self.assertEqual(hcp_import.name_and_person("John", "Rickert", "", "Home Solutions", True), ("John Rickert", ""))
        self.assertEqual(hcp_import.name_and_person("Dee", "", "", "Repair", False), ("Dee", ""))

    def test_import_still_uses_a_real_business_name(self):
        self.assertEqual(hcp_import.name_and_person("Dee", "Jones", "", "Willow Creek Apartments", True), ("Willow Creek Apartments", "Dee Jones"))

    def test_page_lists_and_renames(self):
        self.client.force_login(self.boss)
        c = self.cust("Home Solutions", "John Rickert")
        resp = self.client.get(reverse("label_names"))
        self.assertContains(resp, "Fix label names")
        self.assertContains(resp, f'value="{c.pk}"')
        self.assertNotContains(resp, f'value="{c.pk}" checked')
        resp = self.client.post(reverse("label_names"), {"contact": [c.pk], "action": "rename"}, follow=True)
        self.assertContains(resp, "Renamed 1 customer")
        c.refresh_from_db()
        self.assertEqual(c.name, "John Rickert")

    def test_page_leave_as_is(self):
        self.client.force_login(self.boss)
        c = self.cust("Repair", "Pat Lee")
        self.client.post(reverse("label_names"), {"contact": [c.pk], "action": "fine"})
        c.refresh_from_db()
        self.assertEqual((c.name, c.name_reviewed), ("Repair", True))

    def test_page_needs_owner_permission(self):
        u = get_user_model().objects.create_user("clerk2", "c2@x.com", "pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("label_names")).status_code, 403)
        self.assertEqual(self.client.post(reverse("label_names"), {}).status_code, 403)
