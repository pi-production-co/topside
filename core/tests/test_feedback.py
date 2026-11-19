"""Tests: Send feedback and Setup > Feedback (core/feedback_views.py, FeedbackAdmin)."""
# ruff: noqa
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from .. import assistant, hubs, roles
from ..models import Employee, Feedback
from .common import DashboardBase


class Base(DashboardBase):
    def person(self, role, username=None):
        u = get_user_model().objects.create_user(username or f"fb_{role}", password="pw", is_staff=True, first_name="Pat", last_name="Lee")
        Employee.objects.create(name="Pat Lee", role=role, user=u)
        return u

    def request_for(self, user):
        r = RequestFactory().get("/")
        r.user = user
        return r

    def send(self, user, **data):
        self.client.force_login(user)
        return self.client.post(reverse("feedback"), {"message": "I could not find purchase orders", "kind": "confusing", **data}, follow=False)


class Sending(Base):
    def test_anyone_signed_in_can_send_and_it_is_saved_with_who_and_where(self):
        u = self.person("laborer")
        r = self.send(u, **{"from": "/app/materials/?q=Smith", "title": "Material orders", "screen": "phone"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/app/materials/")                                 # back where they were, without the search
        f = Feedback.objects.get()
        self.assertEqual((f.user, f.who, f.kind, f.status, f.page, f.page_title, f.screen), (u, "Pat Lee", "confusing", "new", "/app/materials/", "Material orders", "phone"))
        self.assertIn("purchase orders", f.message)

    def test_the_page_address_is_kept_only_when_it_is_a_page_of_this_site(self):
        u = self.person("office")
        for bad in ("https://evil.example/x", "//evil.example/x", "javascript:alert(1)", "no-slash", ""):
            self.send(u, **{"from": bad})
        self.assertEqual(set(Feedback.objects.values_list("page", flat=True)), {""})
        Feedback.objects.all().delete()
        self.assertEqual(self.send(u, **{"from": "//evil.example/x"})["Location"], reverse("getting_started"))      # never redirected off the site

    def test_kind_and_screen_fall_back_when_odd(self):
        self.send(self.person("office"), kind="nonsense", screen="fridge")
        f = Feedback.objects.get()
        self.assertEqual((f.kind, f.screen), ("confusing", ""))

    def test_empty_or_huge_messages_are_refused_with_a_reason(self):
        u = self.person("office")
        r = self.send(u, message="  ")
        self.assertContains(r, "few words", status_code=200)
        r = self.send(u, message="x" * 2001)
        self.assertContains(r, "under 2,000", status_code=200)
        self.assertFalse(Feedback.objects.exists())

    def test_a_person_is_limited_per_hour(self):
        u = self.person("office")
        for _ in range(10):
            self.send(u)
        r = self.send(u)
        self.assertContains(r, "wait a little", status_code=200)
        self.assertEqual(Feedback.objects.count(), 10)
        Feedback.objects.update(created_at=timezone.now() - timedelta(hours=2))
        self.assertEqual(self.send(u).status_code, 302)

    def test_not_signed_in_cannot_send(self):
        self.client.logout()
        r = self.client.post(reverse("feedback"), {"message": "hello there"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Feedback.objects.exists())

    def test_the_form_shows_the_page_they_came_from(self):
        self.client.force_login(self.person("laborer"))
        r = self.client.get(reverse("feedback"), {"from": "/app/tasks/", "title": "Tasks"})
        self.assertContains(r, "About the page you were on")
        self.assertContains(r, "Tasks")
        self.assertContains(r, "Something is confusing")
        self.assertContains(r, "Something is not working")
        self.assertContains(r, "An idea")


class Reading(Base):
    def test_owners_read_it_and_a_laborer_cannot(self):
        Feedback.objects.create(who="Pat Lee", kind="idea", message="Add dark mode")
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_feedback_changelist"))
        self.assertContains(r, "Add dark mode")
        self.client.force_login(self.person("laborer"))
        self.assertEqual(self.client.get(reverse("admin:core_feedback_changelist")).status_code, 403)

    def test_an_owner_can_mark_it_seen_or_done_but_not_add_one(self):
        f = Feedback.objects.create(who="Pat", message="Confusing menu")
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("admin:core_feedback_add")).status_code, 403)
        self.client.post(reverse("admin:core_feedback_changelist"), {"action": "mark_seen", "_selected_action": [f.pk]})
        f.refresh_from_db()
        self.assertEqual(f.status, "seen")
        self.client.post(reverse("admin:core_feedback_changelist"), {"action": "mark_done", "_selected_action": [f.pk]})
        f.refresh_from_db()
        self.assertEqual(f.status, "done")

    def test_the_menu_the_hub_and_the_helper_know_about_it(self):
        titles = [i.get("title") for g in settings.NAVIGATION_FULL for i in g.get("items", [])]
        self.assertIn("Send feedback", titles)
        self.assertIn("Feedback", titles)
        Feedback.objects.create(who="A", message="one")
        Feedback.objects.create(who="B", message="two", status="seen")
        counts = hubs._counts(self.request_for(self.boss), {"feedback"})
        self.assertEqual(counts["feedback"], 1)                                        # only the new one waits
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("setup_hub")), "What your team found confusing or broken.")
        mine = {p["url"] for p in assistant.pages_for(self.request_for(self.person("laborer")))}
        self.assertIn(reverse("feedback"), mine)                                       # everyone can find the send page
        self.assertNotIn(reverse("admin:core_feedback_changelist"), mine)              # only owners see the list

    def test_owners_have_the_permission_and_office_does_not(self):
        self.assertTrue(roles.sees_feedback(self.request_for(self.boss)))
        self.assertFalse(roles.sees_feedback(self.request_for(self.person("office"))))


class Links(Base):
    def test_the_ask_topside_box_and_getting_started_link_to_it(self):
        js = (Path(__file__).resolve().parent.parent / "static" / "core" / "assistant.js").read_text(encoding="utf-8")
        self.assertIn("Something confusing? Tell us.", js)
        self.assertIn("/app/feedback/?from=", js)
        self.assertNotIn("location.search", js)                                       # the page's search or details are never passed along
        self.client.force_login(self.person("laborer"))
        r = self.client.get(reverse("getting_started"))
        self.assertContains(r, 'id="gs-feedback"')
        self.assertContains(r, reverse("feedback"))
