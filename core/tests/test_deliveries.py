"""Tests: materials and order tracking, the Deliveries page, flags on jobs, dashboard, reports, demo (r170)."""
# ruff: noqa
from datetime import datetime, time, timedelta

from django.urls import reverse
from django.utils import timezone

from .. import attention, dashboard as dash, deliveries as dv, job_status as js, material_lists as ml, report_builder as rb
from ..demo import pipeline as demo_pipeline
from ..models import MaterialOrder, ScheduleEntry, Supplier
from .common import PhotoBase


class DeliveryBase(PhotoBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        ScheduleEntry.objects.all().delete()
        self.sup = Supplier.objects.create(name="ABC Supply")

    def work(self, job, days, kind="install", status="planned"):
        start = timezone.make_aware(datetime.combine(self.today + timedelta(days=days), time(8, 0)))
        return ScheduleEntry.objects.create(job=job, kind=kind, starts_at=start, ends_at=start + timedelta(hours=8), status=status)

    def order(self, job=None, status="placed", due=None, placed_days=0, **kw):
        placed = timezone.now() - timedelta(days=placed_days) if status != "draft" else None
        return MaterialOrder.objects.create(job=job or self.job1, supplier=self.sup, status=status, delivery_date=due, placed_at=placed, po_number=kw.pop("po", ""), **kw)


class ChangeTests(DeliveryBase):
    def test_status_changes_are_stamped(self):
        o = self.order(status="draft")
        ml.set_status(o, "placed", self.boss)
        self.assertIsNotNone(o.placed_at)
        ml.set_status(o, "confirmed", self.boss)
        self.assertIsNotNone(o.confirmed_at)
        ml.set_status(o, "delivered", self.boss)
        self.assertIsNotNone(o.delivered_at)
        self.assertEqual(o.delivered_by, self.boss)
        ml.set_status(o, "confirmed", self.boss)                                 # going back clears the delivery stamp
        self.assertIsNone(o.delivered_at)

    def test_mark_delivered_needs_a_placed_order_and_can_be_undone(self):
        o = self.order(status="draft")
        with self.assertRaises(dv.DeliveryError):
            dv.mark_delivered(o, self.boss)
        o.status = "confirmed"
        o.confirmed_at = timezone.now()
        o.save()
        dv.mark_delivered(o, self.boss)
        self.assertEqual((o.status, o.delivered_by), ("delivered", self.boss))
        dv.undo_delivered(o)
        self.assertEqual(o.status, "confirmed")
        with self.assertRaises(dv.DeliveryError):
            dv.undo_delivered(o)

    def test_first_date_is_remembered_and_a_slip_shows(self):
        o = self.order(due=self.today + timedelta(days=2))
        self.assertEqual(o.promised_date, self.today + timedelta(days=2))
        dv.reschedule(o, self.today + timedelta(days=5), " 7-10am ", "  C-1  ")
        o.refresh_from_db()
        self.assertEqual((o.promised_date, o.delivery_window, o.confirmation_no), (self.today + timedelta(days=2), "7-10am", "C-1"))
        self.assertEqual(dv.classify(o, None, self.today)["slip"], 3)
        dv.reschedule(o, None)
        self.assertIsNone(MaterialOrder.objects.get(pk=o.pk).delivery_date)
        o.status = "delivered"
        o.save()
        with self.assertRaises(dv.DeliveryError):
            dv.reschedule(o, self.today)


class ClassifyTests(DeliveryBase):
    def test_late_after_crew_crunch_nodate_draft(self):
        t = self.today
        late = dv.classify(self.order(due=t - timedelta(days=2), placed_days=5), None, t)
        self.assertEqual(late["state"], "late")
        self.assertTrue(late["bad"])
        after = dv.classify(self.order(due=t + timedelta(days=6), placed_days=1), t + timedelta(days=2), t)
        self.assertIn("after the crew starts", after["flags"][0])
        fine = dv.classify(self.order(due=t + timedelta(days=1), placed_days=1), t + timedelta(days=4), t)
        self.assertFalse(fine["bad"])
        crunch = dv.classify(self.order(due=None, placed_days=0), t + timedelta(days=2), t)
        self.assertIn("not here yet", crunch["flags"][0])
        nodate = dv.classify(self.order(due=None, placed_days=3), None, t)
        self.assertIn("not given a delivery date", nodate["flags"][0])
        draft = dv.classify(self.order(status="draft"), t + timedelta(days=5), t)
        self.assertIn("has not been placed", draft["flags"][0])
        self.assertEqual(dv.classify(self.order(status="draft"), None, t)["flags"], [])

    def test_no_date_is_not_flagged_once_the_crew_has_started(self):
        o = self.order(due=None, placed_days=5)
        self.assertTrue(dv.classify(o, None, self.today, started=False)["bad"])
        self.assertFalse(dv.classify(o, None, self.today, started=True)["bad"])
        self.work(self.job1, -2)                                                 # an install that began two days ago
        self.assertIn(self.job1.pk, dv.work_started([self.job1.pk]))
        self.assertEqual(dv.flags_bulk([self.job1.pk], self.today), {})
        self.work(self.job2, 3)
        self.assertNotIn(self.job2.pk, dv.work_started([self.job2.pk]))

    def test_orders_imported_from_quickbooks_without_a_date_are_not_chased(self):
        self.order(self.job1, "placed", None, 20, source_ref="PO-1234")
        self.assertEqual(dv.board(self.today)["open"], 0)
        self.assertEqual(dv.flags_bulk([self.job1.pk], self.today), {})
        self.order(self.job1, "placed", self.today - timedelta(days=1), 20, source_ref="PO-1235")      # an imported one that has a date is still tracked
        self.assertEqual(dv.board(self.today)["open"], 1)

    def test_delivered_is_never_flagged(self):
        o = self.order(status="delivered", due=self.today - timedelta(days=9))
        self.assertEqual(dv.classify(o, self.today - timedelta(days=20), self.today), {"state": "delivered", "flags": [], "bad": False, "slip": 0})

    def test_work_day_ignores_done_cancelled_and_non_work_visits(self):
        self.work(self.job1, 1, status="done")
        self.work(self.job1, 2, status="cancelled")
        self.work(self.job1, 3, kind="inspection")
        self.work(self.job1, 9, kind="tearoff")
        self.work(self.job1, 5, kind="install")
        self.assertEqual(dv.work_days([self.job1.pk])[self.job1.pk], self.today + timedelta(days=5))


class BoardTests(DeliveryBase):
    def test_groups(self):
        t = self.today
        a = self.order(self.job1, "confirmed", t - timedelta(days=1), 5)
        self.work(self.job2, 2)
        b = self.order(self.job2, "confirmed", t + timedelta(days=6), 2)
        c = self.order(self.job2, "placed", None, 4)
        d = self.order(self.job1, "draft")
        e = self.order(self.job1, "confirmed", t + timedelta(days=3), 1)
        f = self.order(self.job1, "confirmed", t + timedelta(days=30), 1)
        g = self.order(self.job1, "delivered", t - timedelta(days=4), 6)
        got = {k: {r["order"].pk for r in rows} for k, _, rows in dv.board(t)["groups"]}
        self.assertEqual(got["late"], {a.pk})
        self.assertEqual(got["crunch"], {b.pk})
        self.assertEqual(got["nodate"], {c.pk})
        self.assertEqual(got["draft"], {d.pk})
        self.assertEqual(got["soon"], {e.pk})
        self.assertEqual(got["later"], {f.pk})
        self.assertNotIn(g.pk, set().union(*got.values()))                       # delivered orders are not on the board

    def test_work_scheduled_with_nothing_ordered(self):
        self.work(self.job1, 4)
        self.work(self.job2, 40)                                                 # too far away to matter
        rows = dv.jobs_needing_orders(self.today)
        self.assertEqual([r["job"] for r in rows], [self.job1])
        self.order(self.job1, "draft")                                           # a draft does not count as ordered
        self.assertEqual(len(dv.jobs_needing_orders(self.today)), 1)
        self.order(self.job1, "placed", None, 0)
        self.assertEqual(dv.jobs_needing_orders(self.today), [])

    def test_closed_jobs_are_left_out(self):
        job = self.job("paid", name="Closed Folk", address="9 Done St")
        self.order(job, "confirmed", self.today - timedelta(days=9), 20)
        self.assertEqual(dv.board(self.today)["open"], 0)


class PageTests(DeliveryBase):
    def test_page_and_actions(self):
        o = self.order(self.job1, "confirmed", self.today - timedelta(days=1), 5, po="P-77", confirmed_at=timezone.now())
        self.client.force_login(self.office)
        r = self.client.get(reverse("deliveries"))
        self.assertContains(r, 'id="dl-late"')
        self.assertContains(r, "ABC Supply")
        self.assertContains(r, "Mark delivered")
        self.client.post(reverse("order_reschedule", args=[o.pk]), {"delivery_date": (self.today + timedelta(days=2)).isoformat(), "delivery_window": "7-10am", "confirmation_no": "C-9"})
        o.refresh_from_db()
        self.assertEqual((o.delivery_date, o.confirmation_no), (self.today + timedelta(days=2), "C-9"))
        self.client.post(reverse("order_delivered", args=[o.pk]))
        o.refresh_from_db()
        self.assertEqual(o.status, "delivered")
        self.assertEqual(o.delivered_by, self.office)
        self.assertContains(self.client.get(reverse("deliveries")), "All clear")
        self.client.post(reverse("order_delivered", args=[o.pk]), {"undo": "1"})
        self.assertEqual(MaterialOrder.objects.get(pk=o.pk).status, "confirmed")

    def test_placed_order_becomes_confirmed_when_a_date_is_given(self):
        o = self.order(self.job1, "placed", None, 1)
        self.client.force_login(self.office)
        self.client.post(reverse("order_reschedule", args=[o.pk]), {"delivery_date": (self.today + timedelta(days=4)).isoformat(), "confirm": "1"})
        self.assertEqual(MaterialOrder.objects.get(pk=o.pk).status, "confirmed")

    def test_bad_date_and_unsafe_next(self):
        o = self.order(self.job1, "placed", None, 1)
        self.client.force_login(self.office)
        r = self.client.post(reverse("order_reschedule", args=[o.pk]), {"delivery_date": "99/99/9999", "next": "https://evil.example/"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith("/app/"))
        self.assertIsNone(MaterialOrder.objects.get(pk=o.pk).delivery_date)

    def test_who_may_see_and_change(self):
        o = self.order(self.job1, "confirmed", self.today, 2)
        self.client.force_login(self.al_user)                                    # crew: nothing here
        self.assertEqual(self.client.get(reverse("deliveries")).status_code, 403)
        self.assertEqual(self.client.post(reverse("order_delivered", args=[o.pk])).status_code, 403)
        self.client.force_login(self.dispatch)                                   # dispatcher: may look, not change
        page = self.client.get(reverse("deliveries"))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Mark delivered")
        self.assertEqual(self.client.post(reverse("order_delivered", args=[o.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("order_reschedule", args=[o.pk]), {"delivery_date": "2026-12-01"}).status_code, 403)
        self.assertEqual(MaterialOrder.objects.get(pk=o.pk).status, "confirmed")


class JobIntegrationTests(DeliveryBase):
    def test_job_page_lists_orders_and_flags(self):
        self.order(self.job1, "confirmed", self.today - timedelta(days=2), 6, po="P-1", confirmation_no="C-5")
        self.client.force_login(self.boss)
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(r, 'id="jo-materials"')
        self.assertContains(r, "ABC Supply")
        self.assertContains(r, "conf. C-5")
        self.assertContains(r, "not marked delivered")

    def test_health_and_stuck_page_use_the_flags(self):
        self.work(self.job1, 2)
        js_before = js.health(self.job1, self.today)
        self.assertEqual(js_before["state"], "late")
        self.assertIn("no materials are ordered", js_before["reasons"][0])
        self.order(self.job1, "confirmed", self.today + timedelta(days=1), 1)
        self.assertEqual(js.health(self.job1, self.today)["state"], "ok")
        self.client.force_login(self.boss)
        MaterialOrder.objects.all().update(delivery_date=self.today - timedelta(days=3))
        self.assertContains(self.client.get(reverse("stuck_jobs")), "not marked delivered")

    def test_timeline_shows_when_it_really_arrived(self):
        o = self.order(self.job1, "confirmed", self.today - timedelta(days=3), 6)
        dv.mark_delivered(o, self.boss, timezone.now() - timedelta(days=1))
        text = " | ".join(e["text"] for e in js.timeline(self.job1))
        self.assertIn("Delivered from ABC Supply", text)


class AttentionAndReportTests(DeliveryBase):
    def test_dashboard_items(self):
        self.work(self.job1, 3)
        self.order(self.job2, "confirmed", self.today - timedelta(days=1), 4)
        d = dash.build_dashboard()
        keys = {i["key"]: i for i in attention.build_attention(d, materials=True, urls={"deliveries": "/app/deliveries/"})}
        self.assertEqual(keys["orders_late"]["count"], 1)
        self.assertEqual(keys["need_order"]["count"], 1)
        self.assertFalse([i for i in attention.build_attention(d) if i["key"] in ("orders_late", "need_order")])
        self.client.force_login(self.office)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_report_builder_orders(self):
        self.order(self.job1, "confirmed", self.today - timedelta(days=1), 4, po="P-1")
        self.order(self.job1, "delivered", self.today - timedelta(days=9), 12, po="P-2")
        out = rb.build(rb.clean({"subject": ["orders"], "ff": ["open"], "fo": ["yes"], "fv": [""]}))
        self.assertEqual(out["total"], 1)
        out = rb.build(rb.clean({"subject": ["orders"], "ff": ["late"], "fo": ["yes"], "fv": [""]}))
        self.assertEqual(out["total"], 1)
        out = rb.build(rb.clean({"subject": ["orders"], "group": ["status"]}))
        self.assertEqual({g["name"]: g["count"] for g in out["groups"]}, {"Confirmed": 1, "Delivered": 1})
        self.client.force_login(self.office)
        self.assertContains(self.client.get(reverse("report_builder") + "?subject=orders"), "Material orders")
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("report_builder") + "?subject=orders").status_code, 403)


class DemoTests(DeliveryBase):
    def test_demo_orders_are_added_once(self):
        for i in range(8):
            self.job("scheduled", name=f"Extra {i}", address=f"{i} Test St")
        n = demo_pipeline.add_deliveries()
        self.assertGreaterEqual(n, 5)
        self.assertEqual(demo_pipeline.add_deliveries(), n)
        keys = {k for k, _, rows in dv.board()["groups"] if rows}
        self.assertTrue({"late", "nodate", "draft"} <= keys)
