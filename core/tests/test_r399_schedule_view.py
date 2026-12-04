"""Tests (r399): each person picks the schedule view the Schedule menu opens: asked once, changeable on Getting started and on each view."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from core import schedule_pref
from core.models import OnboardingProgress

from .common import EstimateBase


class ScheduleView(EstimateBase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user("office1", password="pw", is_staff=True)
        self.user.user_permissions.add(*Permission.objects.filter(codename__in=["view_scheduleentry", "change_scheduleentry", "add_scheduleentry"]))
        self.client.force_login(self.user)
        self.home = reverse("schedule_home")

    def test_asked_once_then_remembered(self):
        r = self.client.get(self.home)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "How should Schedule open?")
        for key in ("board", "day", "week"):
            self.assertContains(r, f'id="sc-{key}"')
        r = self.client.post(reverse("schedule_choose"), {"view": "day"})
        self.assertRedirects(r, reverse("schedule_day"), fetch_redirect_response=False)
        self.assertEqual(OnboardingProgress.objects.get(user=self.user).schedule_view, "day")
        self.assertRedirects(self.client.get(self.home), reverse("schedule_day"), fetch_redirect_response=False)

    def test_make_this_my_default_on_a_view(self):
        schedule_pref.put(self.user, "board")
        r = self.client.get(reverse("schedule_board"))
        self.assertContains(r, "Your default")
        r = self.client.get(reverse("schedule_day"))
        self.assertContains(r, "Make this my default")
        nxt = reverse("schedule_day") + "?date=2026-12-08"
        r = self.client.post(reverse("schedule_choose"), {"view": "day", "next": nxt})
        self.assertRedirects(r, nxt, fetch_redirect_response=False)
        self.assertEqual(schedule_pref.get(self.user), "day")
        r = self.client.post(reverse("schedule_choose"), {"view": "week", "next": "https://evil.example/"})
        self.assertRedirects(r, reverse("schedule_week_hours"), fetch_redirect_response=False)       # never sent off the site

    def test_nonsense_is_ignored(self):
        self.client.post(reverse("schedule_choose"), {"view": "sideways"})
        self.assertEqual(schedule_pref.get(self.user), "")

    def test_getting_started_card(self):
        schedule_pref.put(self.user, "week")
        r = self.client.get(reverse("getting_started"))
        self.assertContains(r, 'id="gs-schedule"')
        self.assertContains(r, 'value="week" checked')

    def test_menu_opens_the_chosen_view_and_needs_the_schedule(self):
        self.assertContains(self.client.get(reverse("getting_started")), self.home)            # the sidebar's Schedule link
        nobody = get_user_model().objects.create_user("nosched", password="pw", is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.client.get(self.home).status_code, 403)
        self.assertNotContains(self.client.get(reverse("getting_started")), 'id="gs-schedule"')
