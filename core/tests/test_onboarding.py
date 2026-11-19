"""Tests: the welcome tour and the Getting started checklist (core/onboarding.py)."""
# ruff: noqa
import importlib
import json
import os
from pathlib import Path
from unittest import mock

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.urls import reverse

from .. import assistant, onboarding
from ..models import Employee, OnboardingProgress
from .common import DashboardBase


class Base(DashboardBase):
    def person(self, role, extra="", username=None, first="Sam"):
        u = get_user_model().objects.create_user(username or f"u_{role}{extra}".replace(",", "_"), password="pw", is_staff=True, first_name=first)
        Employee.objects.create(name=f"{first} {role}", role=role, extra_roles=extra, user=u)
        return u

    def request_for(self, user):
        r = RequestFactory().get("/")
        r.user = user
        return r

    def keys(self, user):
        return [s["key"] for s in onboarding.steps_for(self.request_for(user))]


class Steps(Base):
    def test_each_role_gets_steps_that_fit_what_it_does(self):
        self.assertIn("setup", self.keys(self.boss))
        self.assertIn("callqueue", self.keys(self.person("sales")))
        warehouse = self.person("warehouse")
        self.assertIn("orders", self.keys(warehouse))
        self.assertIn("schedule", self.keys(self.person("dispatcher")))
        self.assertIn("pipeline", self.keys(self.person("office")))
        crew = self.keys(self.person("laborer"))
        self.assertIn("clock", crew)
        self.assertNotIn("setup", crew)
        self.assertNotIn("callqueue", self.keys(warehouse))

    def test_a_superuser_with_no_employee_record_counts_as_an_owner(self):
        self.assertEqual(onboarding.tracks_for(self.boss), ["boss"])
        self.assertEqual(onboarding.role_label(self.boss), "Owner")

    def test_a_person_with_two_roles_gets_both_without_repeats(self):
        u = self.person("office", extra="bookkeeper")
        self.assertEqual(onboarding.tracks_for(u), ["office", "books"])
        keys = self.keys(u)
        self.assertEqual(len(keys), len(set(keys)))
        self.assertIn("pipeline", keys)
        self.assertIn("unpaid", keys)

    def test_everyone_gets_the_steps_for_everyone(self):
        for role in ("office", "sales", "laborer"):
            keys = self.keys(self.person(role))
            self.assertIn("two_step", keys)

    def test_a_step_is_never_offered_for_a_page_the_person_cannot_open(self):
        for role in dict(Employee.Role.choices):
            u = self.person(role, username=f"chk_{role}")
            allowed = {p["url"] for p in assistant.pages_for(self.request_for(u))}
            for s in onboarding.steps_for(self.request_for(u)):
                self.assertIn(s["url"], allowed, f"{role}: {s['key']}")

    def test_every_named_page_exists(self):
        from django.urls import reverse as rev
        for entries in list(onboarding.STEPS.values()) + [onboarding.EVERYONE]:
            for key, title, text, name in entries:
                rev(name)                                                                 # raises if the page name is wrong

    def test_every_role_has_a_track(self):
        self.assertEqual(set(onboarding.TRACK_OF_ROLE), set(dict(Employee.Role.choices)))
        for track in set(onboarding.TRACK_OF_ROLE.values()):
            self.assertIn(track, onboarding.STEPS)


class Tour(Base):
    def get(self, user, **q):
        self.client.force_login(user)
        return self.client.get(reverse("onboarding_tour"), q)

    def test_a_new_login_is_shown_the_tour_built_for_them(self):
        u = self.person("sales", first="Dana")
        d = self.get(u).json()
        self.assertTrue(d["show"])
        self.assertTrue(d["csrf"])
        first = d["steps"][0]
        self.assertEqual(first["title"], "Welcome, Dana!")
        self.assertIn("Sales", first["text"])
        titles = [s["title"] for s in d["steps"]]
        self.assertEqual(titles[1], "The menu on the left")
        self.assertIn("Good first steps for you", titles)
        self.assertEqual(titles[-1], "You can come back any time")
        mine = next(s for s in d["steps"] if s["title"] == "Good first steps for you")
        self.assertTrue(all(i["url"].startswith("/") for i in mine["items"]))

    def test_finishing_or_skipping_means_it_is_not_shown_again(self):
        u = self.person("office")
        self.client.force_login(u)
        r = self.client.post(reverse("onboarding_tour_done"), json.dumps({"skipped": True}), content_type="application/json")
        self.assertEqual(r.json(), {"ok": True})
        prog = OnboardingProgress.objects.get(user=u)
        self.assertTrue(prog.tour_done_at)
        self.assertTrue(prog.tour_skipped)
        self.assertFalse(self.client.get(reverse("onboarding_tour")).json()["show"])

    def test_it_can_be_played_again(self):
        u = self.person("office")
        onboarding.finish_tour(u)
        self.assertFalse(self.get(u).json()["show"])
        self.assertTrue(self.get(u, replay="1").json()["show"])

    def test_not_signed_in_or_not_staff_gets_nothing(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("onboarding_tour")).status_code, 403)
        outsider = get_user_model().objects.create_user("outsider", password="pw")
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(reverse("onboarding_tour")).status_code, 403)
        self.assertEqual(self.client.post(reverse("onboarding_tour_done"), "{}", content_type="application/json").status_code, 403)
        self.assertFalse(OnboardingProgress.objects.filter(user=outsider).exists())

    def test_a_bad_body_to_done_is_harmless(self):
        u = self.person("office")
        self.client.force_login(u)
        self.assertEqual(self.client.post(reverse("onboarding_tour_done"), "not json", content_type="application/json").json(), {"ok": True})
        self.assertFalse(OnboardingProgress.objects.get(user=u).tour_skipped)

    def test_the_menu_step_lists_only_what_the_person_can_open(self):
        d = self.get(self.person("warehouse")).json()
        menu = next(s for s in d["steps"] if s["title"] == "The menu on the left")
        text = " ".join(i["label"] + " " + i["text"] for i in menu["items"])
        self.assertIn("Price book", text)
        self.assertNotIn("Import from Housecall Pro", text)

    def test_people_who_already_had_a_login_are_marked_as_having_seen_it(self):
        mig = importlib.import_module("core.migrations.0161_onboarding_progress")
        old = get_user_model().objects.create_user("old_timer", password="pw", is_staff=True)
        OnboardingProgress.objects.filter(user=old).delete()
        from django.db import connection
        from types import SimpleNamespace
        mig.existing_people_have_seen_it(django_apps, SimpleNamespace(connection=connection))
        self.assertTrue(OnboardingProgress.objects.get(user=old).tour_done_at)
        self.assertEqual(OnboardingProgress.objects.filter(user=old).count(), 1)

    def test_a_login_added_later_has_no_progress_row_so_it_sees_the_tour(self):
        u = self.person("laborer")
        self.assertFalse(OnboardingProgress.objects.filter(user=u).exists())
        self.assertTrue(self.get(u).json()["show"])


class AskTopsideWording(Base):
    def finding(self, key):
        self.client.force_login(self.person("office", username=f"w_{key}"))
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": key, "CRM_ASSISTANT": "1"}):
            d = self.client.get(reverse("onboarding_tour")).json()
            page = self.client.get(reverse("getting_started"))
        return next(s for s in d["steps"] if s["title"] == "Finding things"), page

    def test_the_tour_and_page_name_the_button_when_it_is_on(self):
        step, page = self.finding("test-key")
        self.assertIn("Ask Topside", step["text"])
        self.assertContains(page, "Ask Topside")

    def test_they_say_nothing_about_it_when_it_is_off(self):
        step, page = self.finding("")
        self.assertNotIn("Ask Topside", step["text"])
        self.assertNotContains(page, "Ask Topside")
        self.assertIn("search box", step["text"])

    def test_the_checklist_keeps_its_open_links_clear_of_the_floating_button_on_phones(self):
        self.client.force_login(self.person("sales", username="phone"))
        r = self.client.get(reverse("getting_started"))
        self.assertContains(r, "max-width:640px")
        self.assertContains(r, 'class="open-wrap"')


class Page(Base):
    def test_the_page_lists_the_steps_and_offers_the_tour(self):
        self.client.force_login(self.person("sales"))
        r = self.client.get(reverse("getting_started"))
        self.assertContains(r, "Your first steps")
        self.assertContains(r, "Work the call queue")
        self.assertContains(r, "Play the welcome tour")
        self.assertContains(r, "0 of ")
        self.assertContains(r, "core/tour.js")

    def test_ticking_a_step_is_remembered_for_that_person_only(self):
        a, b = self.person("sales", username="ann"), self.person("sales", username="bob")
        self.client.force_login(a)
        self.client.post(reverse("getting_started_toggle"), {"key": "callqueue", "done": "1"})
        self.assertEqual(OnboardingProgress.objects.get(user=a).done_keys, ["callqueue"])
        self.assertContains(self.client.get(reverse("getting_started")), "1 of ")
        self.client.force_login(b)
        self.assertContains(self.client.get(reverse("getting_started")), "0 of ")
        self.client.force_login(a)
        self.client.post(reverse("getting_started_toggle"), {"key": "callqueue", "done": "0"})
        self.assertEqual(OnboardingProgress.objects.get(user=a).done_keys, [])

    def test_a_made_up_step_or_one_for_another_role_is_ignored(self):
        u = self.person("warehouse")
        self.client.force_login(u)
        self.client.post(reverse("getting_started_toggle"), {"key": "nonsense", "done": "1"})
        self.client.post(reverse("getting_started_toggle"), {"key": "callqueue", "done": "1"})
        prog = OnboardingProgress.objects.filter(user=u).first()
        self.assertEqual(prog.done_keys if prog else [], [])

    def test_the_page_is_in_the_my_day_tabs_for_everyone_and_needs_a_sign_in(self):
        from .. import tabs
        self.client.force_login(self.person("laborer"))
        r = self.client.get(reverse("getting_started"))
        self.assertEqual(r.status_code, 200)
        labels = [t["label"] for t in tabs.permitted("my_day", type("R", (), {"user": get_user_model().objects.get(username="u_laborer")})())]
        self.assertIn("Getting started", labels)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("getting_started")).status_code, 302)

    def test_the_help_button_knows_the_page(self):
        pages = assistant.pages_for(self.request_for(self.person("laborer")))
        mine = next(p for p in pages if p["url"] == reverse("getting_started"))
        self.assertIn("new users", mine["hint"])


class Script(Base):
    def test_the_script_never_puts_text_in_as_html_and_only_follows_pages_of_this_site(self):
        js = (Path(__file__).resolve().parent.parent / "static" / "core" / "tour.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)
        self.assertIn('it.url.charAt(1) !== "/"', js)
