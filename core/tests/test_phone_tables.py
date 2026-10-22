"""Tests: wide tables scroll inside their own box on a phone instead of making the whole page scroll sideways (r183)."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class PhoneTableTests(TestCase):
    def test_wide_tables_sit_in_a_scroll_box(self):
        u = get_user_model().objects.create_superuser("phoneboss", "p@x.com", "pw")
        self.client.force_login(u)
        for name in ("inspections", "change_orders", "people_sort", "merge_jobs"):
            html = self.client.get(reverse(name)).content.decode()
            if "<table" in html:
                self.assertIn('class="tbl-scroll"', html, name)
                self.assertEqual(html.count("<table"), html.count("</table>"), name)
