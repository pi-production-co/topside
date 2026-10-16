"""Tests: the fuller time picker is loaded on pages with time boxes."""
# ruff: noqa
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse


class TimePickerLoadedTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@x.com", "pw"))

    def test_script_exists_and_is_on_the_visit_form(self):
        self.assertTrue(finders.find("core/time_choices.js"))
        r = self.client.get(reverse("admin:core_scheduleentry_add"))
        self.assertContains(r, "core/time_choices.js")

    def test_script_is_on_other_admin_pages_too(self):
        r = self.client.get(reverse("admin:core_timeentry_add"))
        self.assertContains(r, "core/time_choices.js")
