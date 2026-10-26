"""Tests: r201 Ninety scorecard push (connection, numbers, linking, sending, the Monday job)."""
import io
import json
import urllib.error
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone as tz

from .. import ninety, ninety_measures as nm, ninety_sync as sync
from ..models import Bill, Invoice, InvoiceLine, Job, NinetyLink, NinetyPush, NinetySettings, Payment, ScheduleEntry, StageDefinition
from .common import PhotoBase

WEEK = date(2026, 10, 12)                 # a Monday
END = date(2026, 10, 18)


def at(d, hour=12):
    return tz.make_aware(datetime(d.year, d.month, d.day, hour, 0))


class Base(PhotoBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("r201boss", "b@x.com", "pw")
        self.client.force_login(self.boss)
        self.env = mock.patch.dict("os.environ", {"NINETY_API_TOKEN": "tok-secret-123"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.calls = []
        self.fail = None

        def fake(method, path, body=None):
            self.calls.append((method, path, body))
            if self.fail:
                raise self.fail
            if path == "/teams":
                return [{"id": "t1", "name": "Leadership"}]
            if path == "/scorecard/kpis/query":
                return {"items": [{"_id": "k1", "title": "Revenue", "unit": "dollar", "type": "active", "userFullName": "A", "scorecards": [{"id": "s", "name": "Weekly", "periodInterval": "weekly"}]},
                                  {"_id": "k2", "title": "New Leads", "unit": "number", "type": "active", "userFullName": "B", "scorecards": []},
                                  {"_id": "k3", "title": "Calculated", "unit": "number", "type": "active", "isSmart": True, "scorecards": []},
                                  {"_id": "k4", "title": "Old", "unit": "number", "type": "archived", "scorecards": []}],
                        "totalPages": 1, "currentPage": 1, "itemsCount": 4, "totalCount": 4}
            return {"id": "x", "value": 1}
        self.p = mock.patch.object(ninety, "_request", side_effect=fake)
        self.p.start()
        self.addCleanup(self.p.stop)

    def mk(self, **kw):
        stage = kw.pop("stage", None) or StageDefinition.objects.first()
        j = Job.objects.get(pk=self.job1.pk)
        j.pk = j.job_number = None
        j.name, j.hcp_id, j.sold_at, j.completed_at = "", "", None, None
        for k, v in kw.items():
            setattr(j, k, v)
        j.stage = stage
        j.save()
        return j


class MeasureTests(Base):
    def test_week_helpers(self):
        self.assertEqual(nm.week_of(date(2026, 10, 14)), (WEEK, END))
        self.assertEqual(nm.last_full_week(date(2026, 10, 19)), (WEEK, END))
        self.assertEqual(nm.last_full_week(date(2026, 10, 25)), (WEEK, END))

    def pay(self, job, cents, day):
        inv = Invoice.objects.filter(job=job).first() or Invoice.objects.create(job=job, status="sent")
        Payment.objects.create(invoice=inv, method="check", amount_cents=cents, received_at=day)

    def test_revenue_by_work_type_counts_payments_in_the_week_less_refunds(self):
        self.job1.work_type = "reroof"; self.job1.save()
        self.pay(self.job1, 500000, date(2026, 10, 13))
        self.pay(self.job1, -25000, date(2026, 10, 17))
        self.pay(self.job1, 999900, date(2026, 10, 19))                       # next week
        self.pay(self.job2, 111100, date(2026, 10, 14))                       # job2 has another work type
        self.assertEqual(nm.revenue_for("reroof")(WEEK, END), Decimal("4750.00"))
        self.assertEqual(nm.revenue_for("repair")(WEEK, END), Decimal("0.00"))

    def test_sales_by_work_type(self):
        a = self.mk(sold_at=date(2026, 10, 15), contract_total_cents=800_000, work_type="repair")
        b = self.mk(sold_at=date(2026, 10, 15), contract_total_cents=1_200_000, work_type="reroof")
        c = self.mk(sold_at=date(2026, 10, 25), contract_total_cents=900_000, work_type="repair")       # next week
        self.assertEqual(nm.sales_for("repair")(WEEK, END), Decimal("8000.00"))
        self.assertEqual(nm.sales_for("reroof")(WEEK, END), Decimal("12000.00"))
        self.assertEqual(nm.sold_dollars(WEEK, END), Decimal("20000.00"))
        self.assertEqual(nm.unclassified(WEEK, END)[0], 0)

    def test_jobs_with_no_work_type_are_counted_as_unclassified(self):
        self.mk(sold_at=date(2026, 10, 15), contract_total_cents=800_000, work_type="")
        self.pay(self.job1, 12300, date(2026, 10, 14))
        Job.objects.filter(pk=self.job1.pk).update(work_type="")
        sold, paid = nm.unclassified(WEEK, END)
        self.assertEqual(sold, 1)
        self.assertEqual(paid, Decimal("123.00"))

    def test_scheduled_means_planned_on_the_calendar_and_not_started(self):
        def visit(job, kind, status, day=20):
            ScheduleEntry.objects.create(job=job, kind=kind, status=status, starts_at=at(date(2026, 11, day)), ends_at=at(date(2026, 11, day), 16))
        a = self.mk(work_type="reroof")
        visit(a, "tearoff", "planned"); visit(a, "install", "confirmed", 21)         # one job, two visits: counts once
        b = self.mk(work_type="reroof")
        visit(b, "tearoff", "in_progress")                                          # started: not scheduled any more
        visit(b, "install", "planned", 22)
        c = self.mk(work_type="reroof")
        visit(c, "delivery", "planned")                                             # only a delivery: no roof visit
        d = self.mk(work_type="reroof")
        visit(d, "install", "cancelled")
        e = self.mk(work_type="repair")
        visit(e, "install", "planned")
        f = self.mk(work_type="pmp")
        visit(f, "install", "planned")                                              # PMP is on no row
        self.assertEqual(nm.scheduled_for("reroof")(WEEK, END), Decimal(1))
        self.assertEqual(nm.scheduled_for("repair")(WEEK, END), Decimal(1))

    def test_ar_ap_and_cash(self):
        inv = Invoice.objects.create(job=self.job1, status="sent")
        InvoiceLine.objects.create(invoice=inv, description="x", quantity=1, unit_price_cents=100_000)
        self.pay(self.job1, 30_000, date(2026, 10, 14))
        Invoice.objects.create(job=self.job1, status="draft")
        self.assertEqual(nm.ar(WEEK, END), Decimal("700.00"))
        self.assertEqual(nm.ap(WEEK, END), Decimal("0.00"))
        from ..models import BillLine, ExpenseAccount, Supplier
        bill = Bill.objects.create(supplier=Supplier.objects.create(name="Acme"), bill_date=WEEK, due_date=END)
        BillLine.objects.create(bill=bill, account=ExpenseAccount.objects.create(code="9999", name="Test"), amount_cents=250_000)
        self.assertEqual(nm.ap(WEEK, END), Decimal("2500.00"))
        self.assertIsNone(nm.cash(WEEK, END))                                  # no bank account in the books

    def test_backlog_is_sold_unfinished_not_lost_whenever_it_started(self):
        base = nm.backlog(WEEK, END)
        self.mk(sold_at=date(2026, 9, 1), contract_total_cents=1_000_000)
        self.mk(sold_at=date(2026, 9, 1), contract_total_cents=300_000, completed_at=date(2026, 10, 1))        # finished: not backlog
        self.mk(contract_total_cents=777_000)                                                                  # not sold
        lost = StageDefinition.objects.filter(key="lost").first() or StageDefinition.objects.create(key="lost", label="Lost", sort_order=99)
        self.mk(sold_at=date(2026, 9, 1), contract_total_cents=555_000, stage=lost)
        self.assertEqual(nm.backlog(WEEK, END) - base, Decimal("10000.00"))

    def test_leads_and_self_generated_leads(self):
        a = self.mk(lead_source="Prospect")
        b = self.mk(lead_source="prospect ")
        c = self.mk(lead_source="Referral")
        Job.objects.filter(pk__in=[a.pk, b.pk, c.pk]).update(created_at=at(date(2026, 10, 14)))
        out = Job.objects.filter(pk=self.job1.pk).update(created_at=at(date(2026, 9, 1)))
        Job.objects.exclude(pk__in=[a.pk, b.pk, c.pk]).update(created_at=at(date(2026, 9, 1)))
        self.assertEqual(nm.leads(WEEK, END), Decimal(3))
        self.assertEqual(nm.self_leads(WEEK, END), Decimal(2))

    def test_callbacks_are_counted_by_week_created(self):
        cb = self.mk(is_callback=True, callback_cost_cents=45_000)
        Job.objects.filter(pk=cb.pk).update(created_at=at(date(2026, 10, 15)))
        self.assertEqual(nm.callbacks(WEEK, END), Decimal(1))
        self.assertEqual(nm.callback_cost(WEEK, END), Decimal("450.00"))

    def test_missed_margin_counts_finished_jobs_under_the_floor(self):
        today = tz.localdate()
        wk = nm.week_of(today - timedelta(days=3))
        thin = self.mk(completed_at=wk[0] + timedelta(days=1), contract_total_cents=1_000_000, qbo_cost_cents=800_000)       # 20%
        fat = self.mk(completed_at=wk[0] + timedelta(days=1), contract_total_cents=1_000_000, qbo_cost_cents=500_000)       # 50%
        nocost = self.mk(completed_at=wk[0] + timedelta(days=1), contract_total_cents=1_000_000)
        self.assertEqual(nm.missed_margin(*wk), Decimal(1))

    def test_lead_source_list_flags_prospect(self):
        self.mk(lead_source="PROSPECT")
        self.mk(lead_source="Website")
        got = {n: mine for n, _c, mine in nm.lead_sources()}
        self.assertTrue(got["PROSPECT"])
        self.assertFalse(got["Website"])

    def test_every_measure_has_a_definition_and_runs(self):
        for key in nm.MEASURES:
            nm.compute(key, WEEK, END)
            self.assertTrue(nm.MEASURES[key][2])

    def test_the_three_scorecards_titles_all_match_a_number(self):
        titles = ["New Leads", "New Self Generated Leads", "Sold Jobs Weekly", "Re-Roof Sales", "Repair Sales", "General Construction Sales", "Re-Roof Revenue",
                  "Repair Revenue", "General Construction Revenue", "Backlog", "A/R", "A/P", "Cash on Hand", "Re-Roofs Scheduled", "Repairs Scheduled",
                  "# Jobs that Missed Margin", "# of Callbacks", "Cost of Callbacks"]
        self.assertEqual(len({nm.match_title(t) for t in titles}), 18)
        self.assertEqual(nm.match_title("  re-roof sales "), "sales_reroof")
        self.assertEqual(nm.match_title("Something else"), "")


class ClientTests(PhotoBase):
    """The real request code, with the network faked."""

    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict("os.environ", {"NINETY_API_TOKEN": "tok-secret-123"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def resp(self, payload):
        r = mock.MagicMock()
        r.read.return_value = json.dumps(payload).encode()
        r.__enter__.return_value = r
        return r

    def http_error(self, code):
        return urllib.error.HTTPError("https://x", code, "x", {}, io.BytesIO(b"{}"))

    def test_no_token_is_explained(self):
        with mock.patch.dict("os.environ", {"NINETY_API_TOKEN": ""}):
            with self.assertRaises(ninety.NinetyError) as cm:
                ninety.check()
        self.assertTrue(cm.exception.auth)

    def test_score_request_shape_and_header(self):
        with mock.patch("urllib.request.urlopen", return_value=self.resp({"id": "z"})) as up:
            ninety.put_score("k1", WEEK, 12.5)
        req = up.call_args[0][0]
        self.assertEqual(req.get_method(), "POST")
        self.assertTrue(req.full_url.endswith("/scorecard/kpis/k1/scores"))
        self.assertEqual(json.loads(req.data), {"periodStartDate": "2026-10-12T00:00:00.000Z", "value": 12.5})
        self.assertEqual(req.get_header("Authorization"), "Bearer tok-secret-123")

    def test_429_waits_and_retries_once(self):
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(429), self.resp([])]) as up, mock.patch("time.sleep") as sl:
            ninety.check()
        self.assertEqual(up.call_count, 2)
        sl.assert_called_once()

    def test_errors_become_plain_messages_without_the_token(self):
        for code, auth in ((401, True), (403, True), (404, False), (400, False), (500, False)):
            with mock.patch("urllib.request.urlopen", side_effect=self.http_error(code)):
                with self.assertRaises(ninety.NinetyError) as cm:
                    ninety.check()
            self.assertEqual(cm.exception.auth, auth)
            self.assertNotIn("tok-secret", str(cm.exception))
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            with self.assertRaises(ninety.NinetyError) as cm:
                ninety.check()
        self.assertIn("Could not reach", str(cm.exception))

    def test_weekly_rows_skips_archived_and_formula_rows_and_pages(self):
        page1 = {"items": [{"_id": "a", "title": "A", "type": "active"}, {"_id": "b", "title": "B", "type": "archived"}], "totalPages": 2}
        page2 = {"items": [{"_id": "c", "title": "C", "type": "active", "isSmart": True}, {"_id": "d", "title": "D", "type": "active"}], "totalPages": 2}
        with mock.patch.object(ninety, "_request", side_effect=[page1, page2]) as rq:
            rows = ninety.weekly_rows()
        self.assertEqual([r["id"] for r in rows], ["a", "d"])
        self.assertEqual(rq.call_args_list[1][0][2]["pageIndex"], 1)


class SyncTests(Base):
    def link(self, key, kid="k1", title="Row"):
        return NinetyLink.objects.create(measure_key=key, kpi_id=kid, kpi_title=title)

    def test_only_linked_rows_are_sent_and_logged(self):
        self.job1.work_type = "reroof"; self.job1.save()
        inv = Invoice.objects.create(job=self.job1, status="sent")
        Payment.objects.create(invoice=inv, method="check", amount_cents=123456, received_at=date(2026, 10, 14))
        self.link("revenue_reroof", "k1", "Re-Roof Revenue")
        res = sync.push(WEEK, user=self.boss)
        self.assertEqual([(r["key"], r["status"]) for r in res], [("revenue_reroof", "sent")])
        sent = [c for c in self.calls if c[0] == "POST"]
        self.assertEqual(sent[0][1], "/scorecard/kpis/k1/scores")
        self.assertEqual(sent[0][2], {"periodStartDate": "2026-10-12T00:00:00.000Z", "value": 1234.56})
        log = NinetyPush.objects.get()
        self.assertTrue(log.ok)
        self.assertEqual(log.by, self.boss)
        self.assertEqual(log.value, Decimal("1234.56"))

    def test_one_number_can_feed_several_rows(self):
        self.link("leads", "k1", "New Leads")
        self.link("leads", "k2", "New Leads")
        res = sync.push(WEEK)
        self.assertEqual([r["status"] for r in res], ["sent", "sent"])
        self.assertEqual(sorted(c[1] for c in self.calls if c[0] == "POST"), ["/scorecard/kpis/k1/scores", "/scorecard/kpis/k2/scores"])
        self.assertEqual(sync.preview(WEEK)[0]["rows"], ["New Leads", "New Leads"])

    def test_a_row_takes_only_one_number(self):
        sync.save_links({"k1": "leads"}, [{"id": "k1", "title": "A"}])
        sync.save_links({"k1": "backlog"}, [{"id": "k1", "title": "A"}])
        self.assertEqual(list(NinetyLink.objects.values_list("measure_key", flat=True)), ["backlog"])

    def test_nothing_to_say_is_skipped_not_sent_as_zero(self):
        self.link("cash", "k9", "Cash on Hand")
        res = sync.push(WEEK)
        self.assertEqual(res[0]["status"], "skipped")
        self.assertEqual([c for c in self.calls if c[0] == "POST"], [])
        self.assertEqual(NinetyPush.objects.count(), 0)

    def test_failure_is_logged_and_an_expired_token_stops_the_rest(self):
        self.link("backlog", "k1")
        self.link("leads", "k2")
        self.fail = ninety.NinetyError("Ninety did not accept the token.", auth=True)
        res = sync.push(WEEK)
        self.assertEqual([r["status"] for r in res], ["failed", "failed"])
        self.assertIn("Not sent", res[1]["message"])
        self.assertEqual(len(self.calls), 1)                                   # the second call was never made
        self.assertEqual(NinetyPush.objects.filter(ok=False).count(), 1)

    def test_save_links_updates_clears_and_keeps_rows_not_shown(self):
        rows = [{"id": "k1", "title": "Revenue"}, {"id": "k2", "title": "Leads"}]
        self.assertEqual(sync.save_links({"k1": "sold_dollars", "k2": "leads"}, rows), 2)
        self.assertEqual(NinetyLink.objects.get(kpi_id="k2").kpi_title, "Leads")
        self.assertEqual(sync.save_links({"k2": ""}, rows), 1)
        self.assertEqual(sync.save_links({}, rows), 1)
        self.assertEqual(NinetyLink.objects.get().kpi_id, "k1")

    def test_auto_match_by_title(self):
        rows = [{"id": "a", "title": "New Leads"}, {"id": "b", "title": "re-roof SALES"}, {"id": "c", "title": "Morale"}]
        self.assertEqual(sync.auto_match(rows), {"a": "leads", "b": "sales_reroof"})

    def test_preview_never_sends(self):
        self.link("backlog")
        out = sync.preview(WEEK)
        self.assertEqual(len(out), len(nm.MEASURES))
        self.assertEqual([c for c in self.calls if c[0] == "POST"], [])


class AutoPushTests(Base):
    def setUp(self):
        super().setUp()
        NinetyLink.objects.create(measure_key="leads", kpi_id="k2", kpi_title="New Leads")
        self.monday = tz.make_aware(datetime(2026, 10, 19, 9, 0))

    def on(self):
        NinetySettings.objects.update_or_create(pk=1, defaults={"auto_push": True})

    def test_off_by_default(self):
        self.assertIsNone(sync.auto_push(self.monday))
        self.assertEqual(self.calls, [])

    def test_sends_once_per_week_then_stays_quiet(self):
        self.on()
        self.assertEqual(sync.auto_push(self.monday)[0]["status"], "sent")
        self.assertEqual(NinetySettings.objects.get().last_auto_week, WEEK)
        n = len(self.calls)
        self.assertIsNone(sync.auto_push(self.monday + timedelta(hours=3)))
        self.assertEqual(len(self.calls), n)
        self.assertEqual(sync.auto_push(self.monday + timedelta(days=7))[0]["status"], "sent")      # next Monday: the next week

    def test_waits_until_six_in_the_morning(self):
        self.on()
        self.assertIsNone(sync.auto_push(tz.make_aware(datetime(2026, 10, 19, 4, 0))))

    def test_catches_up_later_in_the_week_if_monday_was_missed(self):
        self.on()
        self.assertEqual(sync.auto_push(self.monday + timedelta(days=2))[0]["status"], "sent")

    def test_a_dead_token_is_retried_not_marked_done(self):
        self.on()
        self.fail = ninety.NinetyError("bad token", auth=True)
        sync.auto_push(self.monday)
        self.assertIsNone(NinetySettings.objects.get().last_auto_week)

    def test_needs_a_token_and_a_link(self):
        self.on()
        with mock.patch.dict("os.environ", {"NINETY_API_TOKEN": ""}):
            self.assertIsNone(sync.auto_push(self.monday))
        NinetyLink.objects.all().delete()
        self.assertIsNone(sync.auto_push(self.monday))

    def test_reminder_command_runs_it_and_survives_its_failure(self):
        self.on()
        out = io.StringIO()
        with mock.patch.object(sync, "auto_push", side_effect=RuntimeError("boom")):
            call_command("send_reminders", stdout=out)
        self.assertIn("Ninety: not sent", out.getvalue())

    def test_push_command(self):
        out = io.StringIO()
        call_command("push_ninety", "--week", "2026-10-14", stdout=out)
        self.assertIn("New Leads", out.getvalue())
        self.assertEqual(NinetyPush.objects.get().week_start, WEEK)


class PageTests(Base):
    def url(self):
        return reverse("ninety")

    def test_page_shows_numbers_sources_and_never_the_token(self):
        self.mk(lead_source="Prospect")
        r = self.client.get(self.url())
        self.assertContains(r, "Ninety scorecard")
        self.assertContains(r, "Re-Roof Revenue")
        self.assertContains(r, "Prospect")
        self.assertNotContains(r, "tok-secret-123")

    def test_no_token_message(self):
        with mock.patch.dict("os.environ", {"NINETY_API_TOKEN": ""}):
            self.assertContains(self.client.get(self.url()), "NINETY_API_TOKEN")

    def test_check_load_match_link_and_send_flow(self):
        r = self.client.post(self.url(), {"do": "check"}, follow=True)
        self.assertContains(r, "Leadership")
        r = self.client.post(self.url(), {"do": "load"}, follow=True)
        self.assertContains(r, "Found 2 weekly scorecard rows")
        r = self.client.post(self.url(), {"do": "match"}, follow=True)
        self.assertContains(r, "Matched 1 row")
        r = self.client.post(self.url(), {"do": "links", "row_k1": "sold_dollars", "row_k2": "leads"}, follow=True)
        self.assertContains(r, "2 Ninety rows linked")
        r = self.client.post(self.url(), {"do": "push", "week": "2026-10-12"}, follow=True)
        self.assertContains(r, "Sent 2 numbers for the week of October 12")
        self.assertEqual(NinetyPush.objects.filter(ok=True).count(), 2)

    def test_unknown_number_is_refused(self):
        self.client.post(self.url(), {"do": "load"})
        r = self.client.post(self.url(), {"do": "links", "row_k1": "made-up"}, follow=True)
        self.assertContains(r, "not on the list")
        self.assertEqual(NinetyLink.objects.count(), 0)

    def test_send_with_nothing_linked_is_explained(self):
        r = self.client.post(self.url(), {"do": "push"}, follow=True)
        self.assertContains(r, "Nothing is linked")

    def test_failed_send_shows_the_reason(self):
        NinetyLink.objects.create(measure_key="leads", kpi_id="k2", kpi_title="New Leads")
        self.fail = ninety.NinetyError("Ninety had a problem. Try again in a few minutes.")
        r = self.client.post(self.url(), {"do": "push", "week": "2026-10-12"}, follow=True)
        self.assertContains(r, "did not go")

    def test_auto_switch(self):
        self.client.post(self.url(), {"do": "auto", "auto_push": "1"})
        self.assertTrue(NinetySettings.objects.get().auto_push)
        self.client.post(self.url(), {"do": "auto"})
        self.assertFalse(NinetySettings.objects.get().auto_push)

    def test_future_or_bad_week_falls_back(self):
        r = self.client.get(self.url(), {"week": "2099-01-01"})
        self.assertEqual(r.status_code, 200)
        r = self.client.get(self.url(), {"week": "nonsense"})
        self.assertEqual(r.status_code, 200)

    def test_only_people_who_edit_branding_may_use_it(self):
        u = get_user_model().objects.create_user("nope", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.assertEqual(self.client.post(self.url(), {"do": "push"}).status_code, 403)
        self.assertEqual(NinetyPush.objects.count(), 0)
