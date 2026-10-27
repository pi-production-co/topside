"""Tests: lead lists (filters, bulk actions, saved views and "work this list" on the Prospects page)."""
import csv
import io
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from .. import lead_lists, saved_filters
from ..models import Employee, Prospect, SavedFilter
from .common import DashboardBase

URL = None


class Base(DashboardBase):
    def p(self, name, **kw):
        kw.setdefault("phone", "(501) 555-0101")
        return Prospect.objects.create(name=name, **kw)

    def listing(self, query=""):
        r = self.client.get(reverse("admin:core_prospect_changelist") + ("?" + query if query else ""))
        self.assertEqual(r.status_code, 200)
        return sorted(o.name for o in r.context["cl"].result_list)


class FilterTests(Base):
    def test_score_called_follow_email(self):
        hot = self.p("Hot", interest="insurance", email="h@x.co", address="1 A", decision_maker=True, contact_verified=True, address_verified=True)
        cold = self.p("Cold", interest="repair")
        Prospect.objects.filter(pk=cold.pk).update(created_at=timezone.now() - timedelta(days=60))
        self.assertEqual(self.listing("score=hot"), ["Hot"])
        self.assertEqual(self.listing("score=cold"), ["Cold"])
        called = self.p("Called", first_contact_at=timezone.now(), follow_up_on=timezone.localdate() - timedelta(days=1))
        later = self.p("Later", follow_up_on=timezone.localdate() + timedelta(days=3))
        self.assertEqual(self.listing("called=yes"), ["Called"])
        self.assertIn("Hot", self.listing("called=no"))
        self.assertNotIn("Called", self.listing("called=no"))
        self.assertEqual(self.listing("follow=due"), ["Called"])
        self.assertEqual(self.listing("follow=later"), ["Later"])
        self.assertNotIn("Later", self.listing("follow=none"))
        self.assertEqual(self.listing("mail=has"), ["Hot"])
        self.assertEqual(self.listing("mail=auto"), ["Hot"])
        Prospect.objects.filter(pk=hot.pk).update(email_opt_out=True)
        self.assertEqual(self.listing("mail=auto"), [])
        self.assertEqual(self.listing("mail=stopped"), ["Hot"])
        self.assertNotIn("Hot", self.listing("mail=none"))

    def test_ids_replays_the_address(self):
        a, b = self.p("A", source="Facebook"), self.p("B", source="Referral")
        self.assertEqual(lead_lists.ids(self.boss, "source=Facebook"), {a.pk})
        self.assertEqual(lead_lists.ids(self.boss, ""), {a.pk, b.pk})
        self.assertEqual(lead_lists.ids(self.boss, "page=3&p=9&source=Referral"), {b.pk})


class BulkTests(Base):
    def act(self, action, *prospects):
        return self.client.post(reverse("admin:core_prospect_changelist"), {"action": action, "_selected_action": [p.pk for p in prospects]}, follow=True)

    def test_follow_up_actions(self):
        a = self.p("A")
        self.act("follow_today", a)
        a.refresh_from_db()
        self.assertEqual(a.follow_up_on, timezone.localdate())
        self.act("follow_tomorrow", a)
        a.refresh_from_db()
        self.assertEqual(a.follow_up_on, timezone.localdate() + timedelta(days=1))

    def test_assign_and_unassign(self):
        me = Employee.objects.create(name="Me", role="sales", user=self.boss)
        a, b = self.p("A"), self.p("B", assigned_to=me)
        self.act("assign_to_me", a)
        a.refresh_from_db()
        self.assertEqual(a.assigned_to, me)
        self.act("unassign", a, b)
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((a.assigned_to, b.assigned_to), (None, None))

    def test_assign_needs_an_employee_record(self):
        a = self.p("A")
        self.act("assign_to_me", a)
        a.refresh_from_db()
        self.assertIsNone(a.assigned_to)

    def test_stop_and_resume_emails_respects_unsubscribes(self):
        a, b = self.p("A"), self.p("B", email_opt_out=True, sequence_stopped=True)
        self.act("stop_emails", a)
        a.refresh_from_db()
        self.assertTrue(a.sequence_stopped)
        self.act("resume_emails", a, b)
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertFalse(a.sequence_stopped)
        self.assertTrue(b.sequence_stopped)                      # unsubscribed people are never switched back on

    def test_csv_export(self):
        self.p("Pat Lee", email="pat@x.co", source="Referral", interest="insurance")
        r = self.act("export_csv", Prospect.objects.get())
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        rows = list(csv.reader(io.StringIO(r.content.decode())))
        self.assertEqual(rows[0][:3], ["Name", "Phone", "Email"])
        self.assertEqual((rows[1][0], rows[1][2], rows[1][7]), ("Pat Lee", "pat@x.co", "Referral"))

    def test_actions_need_change_permission(self):
        a = self.p("A")
        self.client.force_login(self.limited_user("view_prospect"))
        self.act("follow_today", a)
        a.refresh_from_db()
        self.assertIsNone(a.follow_up_on)


class SavedViewTests(Base):
    def test_prospect_list_can_save_views(self):
        path = reverse("admin:core_prospect_changelist")
        saved_filters.save(self.boss, path, "Hot, never called", "score=hot&called=no", shared=True)
        self.assertEqual(SavedFilter.objects.get().query, "score=hot&called=no")
        self.assertContains(self.client.get(path), 'id="sf-root"')
        self.assertContains(self.client.get(path), 'id="work-list"')


class WorkListTests(Base):
    def test_queue_limited_to_the_list(self):
        self.p("Face", source="Facebook")
        self.p("Ref", source="Referral")
        r = self.client.get(reverse("call_queue") + "?list=source%3DFacebook")
        self.assertContains(r, "Face")
        self.assertNotContains(r, ">Ref<")
        self.assertContains(r, 'id="cq-list"')
        self.assertEqual(r.context["q"]["total"], 1)

    def test_logging_a_call_keeps_the_list(self):
        a = self.p("Face", source="Facebook")
        r = self.client.post(reverse("prospect_log_call", args=[a.pk]), {"outcome": "no_answer", "next": "queue", "list": "source=Facebook"})
        self.assertEqual(r["Location"], reverse("call_queue") + "?list=source%3DFacebook")

    def test_whole_queue_when_no_list(self):
        self.p("A")
        self.assertNotContains(self.client.get(reverse("call_queue")), 'id="cq-list"')
