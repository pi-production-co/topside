"""Tests: the calendar feed (.ics)."""
from datetime import timedelta, timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .. import calendar_feed as cf
from ..models import CalendarFeed, Crew, Employee, ScheduleEntry
from .common import DashboardBase


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        U = get_user_model()
        self.me_user = U.objects.create_user("sam", password="pw", is_staff=True)
        self.me = Employee.objects.create(name="Sam Roofer", user=self.me_user)
        self.other = Employee.objects.create(name="Olly Other")
        self.crew = Crew.objects.create(name="Crew A", lead=self.other)
        self.crew.members.add(self.me)
        self.job = self.job("estimate", name="Pat Hayes; Jr, Esq", address="12 Oak St")

    def visit(self, crew=None, emps=(), days=2, status="planned", kind="install", job=None):
        s = timezone.now() + timedelta(days=days)
        e = ScheduleEntry.objects.create(job=job or self.job, kind=kind, starts_at=s, ends_at=s + timedelta(hours=8), assigned_crew=crew, status=status)
        for p in emps:
            e.employees.add(p)
        return e

    def get(self, user, scope="mine"):
        return self.client.get(reverse(f"calendar_feed_{scope}", args=[cf.feed_for(user).token]))


class FeedTests(Base):
    def test_mine_has_my_crews_visits_and_not_others(self):
        mine = self.visit(crew=self.crew)
        lonely = Crew.objects.create(name="Crew B")
        notmine = self.visit(crew=lonely)
        r = self.get(self.me_user)
        body = r.content.decode()
        self.assertEqual(r["Content-Type"], "text/calendar; charset=utf-8")
        self.assertIn(f"UID:visit-{mine.pk}@", body)
        self.assertNotIn(f"UID:visit-{notmine.pk}@", body)
        self.assertTrue(body.startswith("BEGIN:VCALENDAR\r\n") and body.endswith("END:VCALENDAR\r\n"))
        self.assertIn("LOCATION:12 Oak St", body)

    def test_named_people_replace_the_crew(self):
        v = self.visit(crew=self.crew, emps=[self.other])
        self.assertNotIn(f"visit-{v.pk}@", self.get(self.me_user).content.decode())
        v.employees.add(self.me)
        self.assertIn(f"visit-{v.pk}@", self.get(self.me_user).content.decode())

    def test_cancelled_and_far_away_visits_are_left_out_and_times_are_utc(self):
        c = self.visit(crew=self.crew, status="cancelled")
        far = self.visit(crew=self.crew, days=400)
        ok = self.visit(crew=self.crew)
        body = self.get(self.me_user).content.decode()
        self.assertNotIn(f"visit-{c.pk}@", body)
        self.assertNotIn(f"visit-{far.pk}@", body)
        self.assertIn("DTSTART:" + ok.starts_at.astimezone(dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ"), body)
        self.assertIn("STATUS:TENTATIVE", body)

    def test_text_is_escaped_and_long_lines_folded(self):
        self.visit(crew=self.crew)
        body = self.get(self.me_user).content.decode()
        self.assertIn(r"Pat Hayes\; Jr\, Esq", body)
        for line in body.split("\r\n"):
            self.assertLessEqual(len(line.encode()), 75)
        self.assertEqual(cf._fold("é" * 80).count("\r\n "), 2)

    def test_a_person_with_no_employee_record_gets_an_empty_calendar(self):
        self.visit(crew=self.crew)
        U = get_user_model().objects.create_user("nobody", password="pw", is_staff=True)
        self.assertNotIn("BEGIN:VEVENT", self.get(U).content.decode())

    def test_everyone_feed_needs_the_schedule_permission(self):
        v = self.visit(crew=Crew.objects.create(name="Crew B"))
        self.assertEqual(self.get(self.me_user, "all").status_code, 404)
        r = self.get(self.boss, "all")
        self.assertEqual(r.status_code, 200)
        self.assertIn(f"visit-{v.pk}@", r.content.decode())

    def test_bad_token_and_inactive_login_get_404(self):
        self.assertEqual(self.client.get(reverse("calendar_feed_mine", args=["nope"])).status_code, 404)
        f = cf.feed_for(self.me_user)
        self.me_user.is_active = False
        self.me_user.save()
        self.assertEqual(self.client.get(reverse("calendar_feed_mine", args=[f.token])).status_code, 404)

    def test_replacing_the_link_kills_the_old_one_and_use_is_recorded(self):
        old = cf.feed_for(self.me_user).token
        self.get(self.me_user)
        self.assertIsNotNone(CalendarFeed.objects.get(user=self.me_user).last_fetched_at)
        new = cf.replace_token(self.me_user).token
        self.assertNotEqual(old, new)
        self.assertEqual(self.client.get(reverse("calendar_feed_mine", args=[old])).status_code, 404)
        self.assertEqual(self.client.get(reverse("calendar_feed_mine", args=[new])).status_code, 200)

    def test_response_is_private(self):
        r = self.get(self.me_user)
        self.assertIn("no-cache", r["Cache-Control"])
        self.assertIn("noindex", r["X-Robots-Tag"])


class PageTests(Base):
    def test_page_shows_links_and_replace_works(self):
        self.client.force_login(self.me_user)
        r = self.client.get(reverse("calendar_feed"))
        tok = cf.feed_for(self.me_user).token
        self.assertContains(r, tok)
        self.assertNotContains(r, "all.ics")
        self.client.post(reverse("calendar_feed"), {"do": "replace"})
        self.assertNotEqual(cf.feed_for(self.me_user).token, tok)

    def test_office_sees_the_everyone_link_and_outsiders_are_refused(self):
        self.assertContains(self.client.get(reverse("calendar_feed")), "all.ics")
        U = get_user_model().objects.create_user("nobody", password="pw", is_staff=True)
        self.client.force_login(U)
        self.assertEqual(self.client.get(reverse("calendar_feed")).status_code, 403)
