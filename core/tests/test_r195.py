from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone as tz

from .. import availability as av
from ..models import Employee, ScheduleEntry
from .common import PhotoBase


class R195Base(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("r195boss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        ScheduleEntry.objects.all().delete()
        self.p1 = Employee.objects.create(name="Pat One", role="crew_lead")
        self.p2 = Employee.objects.create(name="Quinn Two", role="laborer")
        self.p3 = Employee.objects.create(name="Robin Three", role="laborer")
        self.p4 = Employee.objects.create(name="Sky Four", role="laborer")

    def book(self, job, who, day_offset=2, hour=8, hours=8):
        d = tz.localdate() + timedelta(days=day_offset)
        from datetime import datetime, time
        s = tz.make_aware(datetime.combine(d, time(hour)))
        e = ScheduleEntry.objects.create(job=job, kind="install", starts_at=s, ends_at=s + timedelta(hours=hours))
        e.employees.add(who)
        return e


class WeekHoursTests(R195Base):
    def test_page_loads_and_shows_blocks(self):
        self.book(self.job1, self.p1, 0)
        r = self.client.get(reverse("schedule_week_hours"), {"lane": f"emp:{self.p1.pk}"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "wh-grid")
        self.assertContains(r, "data-entry")

    def test_compare_capped_at_three(self):
        keys = [f"emp:{p.pk}" for p in (self.p1, self.p2, self.p3, self.p4)]
        r = self.client.get(reverse("schedule_week_hours"), {"lane": keys})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["ncols"], 3)

    def test_default_pick_without_lane(self):
        self.assertEqual(self.client.get(reverse("schedule_week_hours")).status_code, 200)

    def test_needs_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("schedule_week_hours")).status_code, 302)

    def test_panel_include_on_both_pages(self):
        for name in ("schedule_week_hours", "schedule_day"):
            r = self.client.get(reverse(name))
            self.assertContains(r, reverse("schedule_status"), msg_prefix=name)

    def test_day_page_links_to_week_hours(self):
        self.assertContains(self.client.get(reverse("schedule_day")), "Week by the hour")


class AvailabilityTests(R195Base):
    def test_lane_for_job(self):
        self.book(self.job1, self.p1, 3)
        self.assertEqual(av.lane_for_job(self.job1)[0], f"emp:{self.p1.pk}")
        self.assertIsNone(av.lane_for_job(self.job2))

    def test_full_open_and_conflict(self):
        self.book(self.job1, self.p1, 2)
        self.book(self.job2, self.p1, 2, hour=10, hours=4)      # overlaps the first: double-booked
        card = av.build(job=self.job1)
        self.assertEqual(card["mode"], "lane")
        self.assertEqual(len(card["tiles"]), av.DAYS)
        busy = card["tiles"][2]
        self.assertEqual(busy["state"], "full")
        self.assertTrue(busy["conflict"])
        self.assertEqual(card["tiles"][5]["state"], "open")

    def test_company_view_without_lane(self):
        e = ScheduleEntry.objects.create(job=self.job1, kind="install", starts_at=tz.now() + timedelta(days=1), ends_at=tz.now() + timedelta(days=1, hours=3))
        card = av.build(job=self.job2)
        self.assertEqual(card["mode"], "company")
        self.assertEqual(sum(t["count"] for t in card["tiles"]), 1)
        self.assertTrue(e.pk)

    def test_cancelled_visits_do_not_block(self):
        e = self.book(self.job1, self.p1, 2)
        ScheduleEntry.objects.filter(pk=e.pk).update(status="cancelled")
        self.assertTrue(all(t["state"] == "open" for t in av.build(job=self.job1)["tiles"]))

    def test_card_on_job_page_links_to_form_with_day(self):
        self.book(self.job1, self.p1, 4)
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(r, 'id="availability"')
        self.assertContains(r, "day=")
        self.assertContains(r, f"employees={self.p1.pk}")

    def test_card_on_customer_page(self):
        c = self.job1.primary_contact
        r = self.client.get(reverse("customer_page", args=[c.pk]))
        self.assertContains(r, 'id="availability"')

    def test_no_card_without_schedule_permission(self):
        u = get_user_model().objects.create_user("nosched", "n@x.com", "pw", is_staff=True)
        from django.contrib.auth.models import Permission
        u.user_permissions.add(*Permission.objects.filter(codename__in=["view_job", "change_job", "view_contact"]))
        self.client.force_login(u)
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertNotContains(r, 'id="availability"')

    def test_picker_keeps_day(self):
        r = self.client.get(reverse("visit_pick_job"), {"q": "", "day": "2026-11-02", "employees": "3"})
        self.assertContains(r, "day=2026-11-02")


class R196Tests(R195Base):
    def test_customer_new_estimate_button(self):
        c = self.job1.primary_contact
        r = self.client.get(reverse("customer_page", args=[c.pk]))
        self.assertContains(r, 'id="cp-new-estimate"')
        self.assertContains(r, f"job={self.job1.pk}&amp;version=")

    def test_customer_new_estimate_hidden_without_permission(self):
        u = get_user_model().objects.create_user("noest", "n@x.com", "pw", is_staff=True)
        from django.contrib.auth.models import Permission
        u.user_permissions.add(*Permission.objects.filter(codename__in=["view_contact", "view_job"]))
        self.client.force_login(u)
        r = self.client.get(reverse("customer_page", args=[self.job1.primary_contact.pk]))
        self.assertNotContains(r, 'id="cp-new-estimate"')

    def test_deliveries_under_materials(self):
        from django.conf import settings
        groups = {g["title"]: [i["title"] for i in g["items"]] for g in settings.UNFOLD["SIDEBAR"]["navigation"]}
        self.assertIn("Deliveries", groups["Materials"])
        self.assertNotIn("Deliveries", groups["Schedule & deliveries"])

    def _crew(self):
        u = get_user_model().objects.create_user("fieldcrew", "f@x.com", "pw", is_staff=True)
        emp = Employee.objects.create(name="Field Fred", role="laborer", user=u)
        self.client.force_login(u)
        return u, emp

    def test_crew_can_add_note_from_field_page(self):
        import json
        from ..models import Note
        u, emp = self._crew()
        r = self.client.post(reverse("myday_note"), json.dumps({"job": self.job1.pk, "body": "Gate code 4412"}), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        n = Note.objects.get(job=self.job1, body="Gate code 4412")
        self.assertEqual(n.author, u)

    def test_note_needs_text_and_employee(self):
        import json
        u, emp = self._crew()
        r = self.client.post(reverse("myday_note"), json.dumps({"job": self.job1.pk, "body": "  "}), content_type="application/json")
        self.assertEqual(r.json()["ok"], False)
        self.client.force_login(self.boss)       # a login not linked to an employee
        r = self.client.post(reverse("myday_note"), json.dumps({"job": self.job1.pk, "body": "x"}), content_type="application/json")
        self.assertEqual(r.status_code, 403)

    def test_field_page_shows_note_button(self):
        u, emp = self._crew()
        self.book(self.job1, emp, 0)
        self.assertContains(self.client.get(reverse("field_mode")), "fm-notebtn")
