"""Tests: two-step sign-in is required for owners, executives, bookkeepers and accountants, from a date set in Setup > Branding (core/two_step.py, core/middleware.py RequireTwoStep)."""
# ruff: noqa
from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .. import branding, onboarding, two_step
from ..models import Employee, TwoStep
from .common import DashboardBase

TODAY = lambda: timezone.localdate()


class Base(DashboardBase):
    def person(self, role, username=None, extra="", staff=True, active=True):
        u = get_user_model().objects.create_user(username or f"ts_{role}{extra}".replace(",", "_"), password="pw", is_staff=staff, is_active=active)
        Employee.objects.create(name=f"P {role}", role=role, extra_roles=extra, user=u)
        return u

    def start(self, days):
        """Set the start date `days` from today (negative = already begun); None clears it."""
        b = branding.current()
        b.two_step_required_from = None if days is None else TODAY() + timedelta(days=days)
        b.save()

    def turn_on(self, user):
        TwoStep.objects.update_or_create(user=user, defaults={"secret": two_step.new_secret(), "enabled": True, "recovery": ""})


class Who(Base):
    def test_the_four_roles_must_and_the_others_need_not(self):
        for role in ("owner", "executive", "bookkeeper", "accountant"):
            self.assertTrue(two_step.required_for(self.person(role)), role)
        for role in ("office", "dispatcher", "sales", "pm", "warehouse", "marketing", "crew_lead", "laborer"):
            self.assertFalse(two_step.required_for(self.person(role)), role)

    def test_any_one_of_a_persons_roles_counts(self):
        self.assertTrue(two_step.required_for(self.person("office", extra="bookkeeper")))

    def test_a_superuser_with_no_employee_record_counts_as_an_owner_and_non_staff_or_inactive_do_not(self):
        self.assertTrue(two_step.required_for(self.boss))
        User = get_user_model()
        self.assertFalse(two_step.required_for(User.objects.create_user("plain", password="pw")))                         # not a staff login
        self.assertFalse(two_step.required_for(User.objects.create_user("gone", password="pw", is_staff=True, is_superuser=True, is_active=False)))
        self.assertFalse(two_step.required_for(None))


class State(Base):
    def test_nothing_is_asked_until_a_date_is_set(self):
        self.assertEqual(two_step.state(self.person("owner")), "off")

    def test_before_the_date_it_is_a_reminder_and_from_the_date_it_is_enforced(self):
        u = self.person("owner")
        self.start(3)
        self.assertEqual(two_step.state(u), "reminder")
        self.start(0)
        self.assertEqual(two_step.state(u), "enforced")
        self.start(-10)
        self.assertEqual(two_step.state(u), "enforced")

    def test_someone_who_has_it_on_or_is_not_required_is_never_asked(self):
        self.start(-1)
        owner = self.person("owner")
        self.turn_on(owner)
        self.assertEqual(two_step.state(owner), "off")
        self.assertEqual(two_step.state(self.person("laborer")), "off")

    def test_the_demo_and_the_emergency_switch_turn_it_off(self):
        self.start(-1)
        u = self.person("owner")
        with override_settings(DEMO_MODE=True):
            self.assertEqual(two_step.state(u), "off")
        with override_settings(REQUIRE_TWO_STEP=False):
            self.assertEqual(two_step.state(u), "off")
            self.assertFalse(two_step.locked_in(u))


class Gate(Base):
    def test_from_the_date_a_required_person_is_taken_to_set_it_up_and_can_do_little_else(self):
        self.start(-1)
        u = self.person("owner")
        self.client.force_login(u)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual((r.status_code, r["Location"]), (302, reverse("two_step")))
        page = self.client.get(reverse("two_step"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Your role requires two-step sign-in")
        self.assertContains(page, "Set it up below")
        self.assertEqual(self.client.post(reverse("admin:core_job_changelist"), {}).status_code, 302)        # not even a POST elsewhere
        self.assertEqual(self.client.get(reverse("admin:password_change")).status_code, 200)               # the password pages stay open
        self.assertIn(self.client.post(reverse("admin:logout")).status_code, (200, 302))                   # and so does signing out

    def test_the_explanation_shows_once_after_the_redirect(self):
        self.start(-1)
        self.client.force_login(self.person("owner"))
        r = self.client.get(reverse("dashboard"), follow=True)
        self.assertContains(r, "Your role needs two-step sign-in")

    def test_setting_it_up_opens_everything_again(self):
        self.start(-1)
        u = self.person("owner")
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 302)
        self.client.post(reverse("two_step"), {"action": "start"})
        ts = TwoStep.objects.get(user=u)
        code = two_step.code_at(ts.secret)
        self.client.post(reverse("two_step"), {"action": "confirm", "code": code})
        self.assertTrue(two_step.is_on(u))
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_people_in_other_roles_are_not_affected(self):
        self.start(-30)
        self.client.force_login(self.person("office"))
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_with_no_date_set_nobody_is_stopped(self):
        self.start(None)
        self.client.force_login(self.person("owner"))
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_the_emergency_switch_lets_everyone_back_in(self):
        self.start(-1)
        self.client.force_login(self.person("owner"))
        with override_settings(REQUIRE_TWO_STEP=False):
            self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_a_person_who_has_it_on_is_not_stopped(self):
        self.start(-1)
        u = self.person("owner")
        self.turn_on(u)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_before_the_date_there_is_a_reminder_once_a_day_and_no_gate(self):
        self.start(5)
        self.client.force_login(self.person("accountant"))
        first = self.client.get(reverse("dashboard"))
        self.assertEqual(first.status_code, 200)
        self.assertContains(first, "will need two-step sign-in from")
        second = self.client.get(reverse("dashboard"))
        self.assertNotContains(second, "will need two-step sign-in from")


class SwitchingOff(Base):
    def test_a_required_person_cannot_switch_it_off_once_it_applies_but_others_can(self):
        u = self.person("bookkeeper")
        self.turn_on(u)
        self.client.force_login(u)
        self.start(None)
        self.client.post(reverse("two_step"), {"action": "off", "password": "pw"})
        self.assertFalse(two_step.is_on(u))                                                              # before there is a requirement it is optional
        self.turn_on(u)
        self.start(-1)
        r = self.client.post(reverse("two_step"), {"action": "off", "password": "pw"})
        self.assertContains(r, "cannot be switched off")
        self.assertTrue(two_step.is_on(u))
        other = self.person("office")
        self.turn_on(other)
        self.client.force_login(other)
        self.client.post(reverse("two_step"), {"action": "off", "password": "pw"})
        self.assertFalse(two_step.is_on(other))

    def test_an_owner_can_still_reset_someone_who_lost_their_phone(self):
        victim = self.person("executive")
        self.turn_on(victim)
        self.client.force_login(self.boss)
        self.client.post(reverse("admin:auth_user_changelist"), {"action": "reset_two_step", "_selected_action": [victim.pk]})
        self.assertFalse(two_step.is_on(victim))

    def test_the_reset_command_for_when_no_owner_can(self):
        victim = self.person("owner", username="locked_out")
        self.turn_on(victim)
        out = StringIO()
        call_command("reset_two_step", "Locked_Out", stdout=out)
        self.assertIn("switched off", out.getvalue())
        self.assertFalse(two_step.is_on(victim))
        out = StringIO()
        call_command("reset_two_step", "locked_out", stdout=out)
        self.assertIn("was not on", out.getvalue())
        with self.assertRaises(CommandError):
            call_command("reset_two_step", "nobody")


class Settings(Base):
    def test_the_date_is_set_on_the_branding_page(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_brandsettings_changelist"), follow=True)
        self.assertContains(r, "Require two-step sign-in from")
        self.assertContains(r, "Sign-in security")

    def test_the_users_list_shows_who_must_use_it(self):
        self.person("owner", username="visible_owner")
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("admin:auth_user_changelist")), "Must use two-step")

    def test_the_checklist_step_says_when_it_is_required(self):
        self.start(7)
        u = self.person("owner")
        from django.test import RequestFactory
        r = RequestFactory().get("/")
        r.user = u
        step = next(s for s in onboarding.steps_for(r) if s["key"] == "two_step")
        self.assertTrue(step["text"].startswith("Your role requires it."))
        self.start(None)
        step = next(s for s in onboarding.steps_for(r) if s["key"] == "two_step")
        self.assertFalse(step["text"].startswith("Your role requires it."))
