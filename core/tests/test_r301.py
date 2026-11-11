"""Tests: the customer page stays readable for customers with many addresses and jobs (r301)."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from ..models import Contact, Job, Property, StageDefinition


class BigCustomerTests(TestCase):
    def setUp(self):
        self.stage = StageDefinition.objects.create(key="lead", label="Lead", sort_order=1, applies_to="both")
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@x.com", "pw"))

    def make(self, props, jobs_each):
        c = Contact.objects.create(name="Big U")
        for i in range(props):
            p = Property.objects.create(contact=c, address=f"{i + 1} Campus Dr", city="Conway", state="AR", zip_code="72035")
            for _ in range(jobs_each):
                Job.objects.create(site=p, primary_contact=c, stage=self.stage)
        return c

    def test_many_addresses_and_jobs_get_search_and_a_cap(self):
        c = self.make(12, 4)                       # 12 addresses, 48 jobs
        html = self.client.get(reverse("customer_page", args=[c.pk])).content.decode()
        self.assertIn("Search addresses", html)
        self.assertIn("Search jobs by number", html)
        self.assertIn("compact", html)
        self.assertIn("Show map", html)             # maps are tucked behind a button
        self.assertIn("+ 1 more at this address", html)       # 4 jobs at an address: 3 shown plus a note
        self.assertEqual(html.count('class="cp-prop cp-row"'), 12)    # nothing is dropped, the page just hides rows

    def test_small_customer_page_is_unchanged(self):
        c = self.make(2, 1)
        html = self.client.get(reverse("customer_page", args=[c.pk])).content.decode()
        self.assertNotIn("Search addresses", html)
        self.assertNotIn("Search jobs by number", html)
        self.assertNotIn("mapbtn\" style", "") or self.assertNotIn("class=\"cp-filter compact", html)
