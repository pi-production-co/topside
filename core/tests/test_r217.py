"""Tests: the call queue (core/call_queue.py) and the Log a call changes that keep it moving."""
from datetime import timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from .. import call_queue, leads
from ..models import Employee, Prospect
from .common import DashboardBase


class Base(DashboardBase):
    def p(self, name, phone="(501) 555-0101", **kw):
        return Prospect.objects.create(name=name, phone=phone, **kw)

    def names(self, scope="all", order="wait"):
        return [i["prospect"].name for i in call_queue.build(self.boss, scope, order=order)["items"]]

    def age(self, p, **delta):
        Prospect.objects.filter(pk=p.pk).update(created_at=timezone.now() - timedelta(**delta), updated_at=timezone.now() - timedelta(**delta))


class OrderTests(Base):
    def test_never_called_then_due_then_quiet(self):
        today = timezone.localdate()
        never = self.p("Never")
        due = self.p("Due", first_contact_at=timezone.now(), follow_up_on=today - timedelta(days=2))
        quiet = self.p("Quiet", first_contact_at=timezone.now())
        self.age(quiet, days=5)
        self.assertEqual(self.names(), ["Never", "Due", "Quiet"])

    def test_longest_waiting_first_and_oldest_due_first(self):
        a, b = self.p("A"), self.p("B")
        self.age(a, hours=1)
        self.age(b, hours=30)
        self.assertEqual(self.names(), ["B", "A"])
        today = timezone.localdate()
        Prospect.objects.all().update(first_contact_at=timezone.now())
        Prospect.objects.filter(pk=a.pk).update(follow_up_on=today - timedelta(days=1))
        Prospect.objects.filter(pk=b.pk).update(follow_up_on=today - timedelta(days=4))
        self.assertEqual(self.names(), ["B", "A"])

    def test_left_out(self):
        self.p("NoPhone", phone="")
        self.p("Done", status="not_a_fit")
        self.p("Became", status="converted")
        self.p("Future", first_contact_at=timezone.now(), follow_up_on=timezone.localdate() + timedelta(days=3))
        self.p("Fresh", first_contact_at=timezone.now())
        q = call_queue.build(self.boss, "all")
        self.assertEqual(q["total"], 0)
        self.assertEqual(q["no_phone"], 1)

    def test_mine_means_mine_and_unassigned(self):
        me = Employee.objects.create(name="Me", role="sales", user=self.boss)
        other = Employee.objects.create(name="Other", role="sales")
        self.p("Mine", assigned_to=me)
        self.p("Free")
        self.p("Theirs", assigned_to=other)
        self.assertEqual(sorted(self.names("mine")), ["Free", "Mine"])
        self.assertEqual(len(self.names("all")), 3)


class MovingTests(Base):
    def test_no_answer_pushes_to_tomorrow(self):
        pr = self.p("Ring", first_contact_at=timezone.now(), follow_up_on=timezone.localdate() - timedelta(days=2))
        leads.log_call(pr, self.boss, "no_answer")
        pr.refresh_from_db()
        self.assertEqual(pr.follow_up_on, timezone.localdate() + timedelta(days=1))
        self.assertEqual(self.names(), [])

    def test_spoke_clears_a_due_follow_up(self):
        pr = self.p("Spoke", first_contact_at=timezone.now(), follow_up_on=timezone.localdate())
        leads.log_call(pr, self.boss, "reached")
        pr.refresh_from_db()
        self.assertIsNone(pr.follow_up_on)
        self.assertEqual(self.names(), [])

    def test_wrong_number(self):
        a = self.p("NoEmail")
        b = self.p("HasEmail", email="x@example.com")
        leads.log_call(a, self.boss, "wrong_number")
        leads.log_call(b, self.boss, "wrong_number")
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((a.status, b.status), ("not_a_fit", "contacted"))
        self.assertEqual(self.names(), [])

    def test_a_chosen_follow_up_still_wins(self):
        pr = self.p("Pick")
        d = timezone.localdate() + timedelta(days=5)
        leads.log_call(pr, self.boss, "no_answer", follow_up=d)
        pr.refresh_from_db()
        self.assertEqual(pr.follow_up_on, d)


class PageTests(Base):
    def test_shows_first_and_logs_back_to_queue(self):
        a, b = self.p("First", phone="(501) 555-0111"), self.p("Second")
        self.age(a, hours=5)
        r = self.client.get(reverse("call_queue"))
        self.assertContains(r, "First")
        self.assertContains(r, "Up next")
        self.assertContains(r, 'href="tel:+15015550111"')
        r = self.client.post(reverse("prospect_log_call", args=[a.pk]), {"outcome": "no_answer", "next": "queue"})
        self.assertRedirects(r, reverse("call_queue"), fetch_redirect_response=False)
        self.assertEqual(self.names(), ["Second"])

    def test_work_a_chosen_one(self):
        self.p("First")
        b = self.p("Second", phone="(501) 555-0122")
        self.assertContains(self.client.get(reverse("call_queue") + f"?p={b.pk}"), 'id="cq-log"')
        self.assertContains(self.client.get(reverse("call_queue") + f"?p={b.pk}"), "+15015550122")

    def test_empty(self):
        self.assertContains(self.client.get(reverse("call_queue")), "Nobody to call")

    def test_needs_permission(self):
        self.client.force_login(self.limited_user("view_job"))
        self.assertEqual(self.client.get(reverse("call_queue")).status_code, 403)
