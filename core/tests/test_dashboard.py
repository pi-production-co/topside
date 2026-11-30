"""Tests: dashboard."""
# ruff: noqa
from .common import (
    BrandSettings,
    Communication,
    Contact,
    Crew,
    DashboardBase,
    Employee,
    Estimate,
    EstimateLine,
    IntegrityError,
    Invoice,
    InvoiceLine,
    Job,
    JobStageHistory,
    MyDayBase,
    Note,
    Payment,
    Permission,
    ScheduleEntry,
    TODAY,
    TimeEntry,
    dash,
    date,
    get_user_model,
    mw,
    myday,
    ps,
    reverse,
    roles,
    timedelta,
    timezone,
    vl,
)


class DashboardPeriodTests(DashboardBase):
    def test_month_compares_same_span_of_last_month(self):
        s, e, ps, pe, *_ = dash.period_bounds("month", TODAY)
        self.assertEqual((s, e, ps, pe), (date(2026, 10, 1), TODAY, date(2026, 9, 1), date(2026, 9, 15)))

    def test_month_clamps_short_previous_month(self):
        _s, _e, ps, pe, *_ = dash.period_bounds("month", date(2026, 3, 31))
        self.assertEqual((ps, pe), (date(2026, 2, 1), date(2026, 2, 28)))

    def test_january_looks_back_into_december(self):
        _s, _e, ps, pe, *_ = dash.period_bounds("month", date(2026, 1, 20))
        self.assertEqual((ps, pe), (date(2025, 12, 1), date(2025, 12, 20)))

    def test_last30_and_year(self):
        s, e, ps, pe, *_ = dash.period_bounds("last30", TODAY)
        self.assertEqual((s, e, ps, pe), (date(2026, 9, 16), TODAY, date(2026, 8, 17), date(2026, 9, 15)))
        self.assertEqual((e - s).days, (pe - ps).days)
        s, e, ps, pe, *_ = dash.period_bounds("year", date(2024, 2, 29))
        self.assertEqual((s, ps, pe), (date(2024, 1, 1), date(2023, 1, 1), date(2023, 2, 28)))

    def test_unknown_range_falls_back_to_month(self):
        self.assertEqual(dash.build_dashboard("bogus", today=TODAY).range_key, "month")


class DashboardNumbersTests(DashboardBase):
    def stat(self, d, key):
        return next(s for s in d.stats if s.key == key)

    def test_sold_and_collected_with_previous_period(self):
        a = self.job("contracted", name="A", contract_total_cents=1000000, sold_at=date(2026, 10, 3))
        self.job("contracted", name="B", contract_total_cents=500000, sold_at=date(2026, 10, 20))   # after 'today': not counted
        self.job("contracted", name="C", contract_total_cents=400000, sold_at=date(2026, 9, 10))     # previous period
        self.job("contracted", name="D", contract_total_cents=900000, sold_at=date(2026, 9, 20))     # prev month, but after 9/15
        inv = self.invoice(a, 1000000)
        Payment.objects.create(invoice=inv, method="check", amount_cents=300000, received_at=date(2026, 10, 5))
        Payment.objects.create(invoice=inv, method="check", amount_cents=-50000, received_at=date(2026, 10, 6))   # refund
        Payment.objects.create(invoice=inv, method="check", amount_cents=70000, received_at=date(2026, 9, 2))
        d = dash.build_dashboard("month", today=TODAY)
        sold, got = self.stat(d, "sold"), self.stat(d, "collected")
        self.assertEqual((sold.value, sold.prev, sold.sub), (1000000, 400000, "1 job"))
        self.assertEqual((got.value, got.prev), (250000, 70000))
        self.assertEqual((sold.change, sold.direction), (150, "up"))

    def test_change_is_none_when_nothing_before_and_down_is_negative(self):
        self.assertIsNone(dash.Stat("x", "X", 5, 0).change)
        s = dash.Stat("x", "X", 50, 100)
        self.assertEqual((s.change, s.direction), (-50, "down"))
        self.assertEqual(dash.Stat("x", "X", 7, 7).direction, "same")

    def test_completed_and_new_counts(self):
        self.job("complete", name="A", completed_at=date(2026, 10, 2))
        self.job("complete", name="B", completed_at=date(2026, 9, 2))
        d = dash.build_dashboard("month", today=timezone.localdate())
        self.assertEqual(self.stat(d, "new_jobs").value, 2)           # created just now, within this month
        self.assertEqual(self.stat(d, "new_customers").value, 2)

    def test_pipeline_numbers_ignore_closed_stages(self):
        self.job("estimate", name="A", contract_total_cents=500000)
        self.job("paid", name="B", contract_total_cents=900000)
        d = dash.build_dashboard("month", today=TODAY)
        self.assertEqual((d.pipeline["open_jobs"], d.pipeline["open_value_cents"]), (1, 500000))
        self.assertNotIn("Paid", [s["label"] for s in d.stages])
        self.assertEqual(next(s for s in d.stages if s["label"] == "Estimate")["count"], 1)

    def test_receivables_use_real_balances(self):
        j = self.job("invoiced", name="A")
        self.invoice(j, 100000, due=date(2026, 10, 1), paid=40000)         # owes 600.00, overdue
        self.invoice(j, 50000, due=date(2026, 11, 1))                       # owes 500.00, not due
        self.invoice(j, 80000, due=date(2026, 9, 1), paid=80000)            # fully paid: ignored
        self.invoice(j, 70000, status="draft")                              # draft: counted separately
        self.invoice(j, 60000, status="void")                               # void: ignored
        r = dash.build_dashboard("month", today=TODAY).receivables
        self.assertEqual((r["owed_cents"], r["owed_count"]), (60000 + 50000, 2))
        self.assertEqual((r["overdue_cents"], r["overdue_count"], r["draft_count"]), (60000, 1, 1))

    def test_history_has_six_months_oldest_first_and_scales_bars(self):
        j = self.job("contracted", name="A", contract_total_cents=800000, sold_at=date(2026, 10, 2))
        self.job("contracted", name="B", contract_total_cents=400000, sold_at=date(2026, 5, 2))   # outside window
        inv = self.invoice(j, 800000)
        Payment.objects.create(invoice=inv, method="check", amount_cents=200000, received_at=date(2026, 8, 10))
        h = dash.build_dashboard("month", today=TODAY).history
        self.assertEqual(len(h), 6)
        self.assertEqual(h[0]["label"], "May")
        self.assertEqual((h[-1]["sold_cents"], h[-1]["sold_pct"]), (800000, 100))
        self.assertEqual((h[3]["collected_cents"], h[3]["collected_pct"]), (200000, 25))
        self.assertEqual(h[0]["sold_cents"], 400000)

    def test_rep_and_type_breakdown(self):
        self.job("contracted", name="A", contract_total_cents=600000, sold_at=date(2026, 10, 2), sales_rep=self.rep, job_type="retail")
        self.job("contracted", name="B", contract_total_cents=300000, sold_at=date(2026, 10, 3), job_type="insurance")
        d = dash.build_dashboard("month", today=TODAY)
        self.assertEqual([(r["name"], r["value_cents"], r["pct"]) for r in d.reps], [("Sam Sales", 600000, 100), ("No rep", 300000, 50)])
        self.assertEqual([(t["key"], t["count"]) for t in d.types], [("retail", 1), ("insurance", 1)])


class DashboardScheduleTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.crew = Crew.objects.create(name="Crew A")
        self.j = self.job("scheduled", name="Hayes", address="1 Main")
        self.now = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)   # local, so "today" is today at any hour

    def visit(self, days=0, kind="install", hours=3, **kw):
        s = timezone.localtime(self.now).replace(hour=9) + timedelta(days=days)
        return ScheduleEntry.objects.create(job=self.j, kind=kind, starts_at=s, ends_at=s + timedelta(hours=hours), **kw)

    def sched(self):
        return dash.build_dashboard("month").schedule

    def test_today_list_skips_cancelled_and_done(self):
        keep = self.visit(0, assigned_crew=self.crew)
        self.visit(0, kind="cleanup", assigned_crew=self.crew, status="cancelled")
        self.visit(0, kind="tearoff", assigned_crew=self.crew, status="done")
        self.visit(1, kind="inspection", assigned_crew=self.crew)
        s = self.sched()
        self.assertEqual([v["id"] for v in s["today"]], [keep.pk])
        self.assertEqual((s["today_count"], s["week_count"]), (1, 2))
        self.assertEqual(s["today"][0]["customer"], "Hayes")

    def test_unassigned_count_matches_visit_list_rules(self):
        self.visit(1, assigned_crew=self.crew)
        self.visit(2, kind="tearoff")                                  # nobody: counts
        self.visit(3, kind="delivery")                                 # deliveries need nobody
        self.visit(30, kind="install")                                 # beyond two weeks
        self.visit(4, kind="cleanup", status="cancelled")              # cancelled
        s = self.sched()
        self.assertEqual(s["unassigned_count"], 1)
        listed = vl.build_visit_list(needs_assignment=True).total_visits
        self.assertEqual(listed - 1, s["unassigned_count"])            # the list also shows the one 30 days out

    def test_person_counts_as_assigned_and_is_not_double_counted(self):
        v = self.visit(2, kind="tearoff")
        v.employees.add(Employee.objects.create(name="A", role="laborer"), Employee.objects.create(name="B", role="laborer"))
        self.visit(3, kind="install")
        self.assertEqual(self.sched()["unassigned_count"], 1)

    def test_more_today_when_over_limit(self):
        for i in range(dash.TODAY_LIMIT + 2):
            self.visit(0, assigned_crew=self.crew)
        s = self.sched()
        self.assertEqual((len(s["today"]), s["more_today"], s["today_count"]), (dash.TODAY_LIMIT, 2, dash.TODAY_LIMIT + 2))


class DashboardActivityTests(DashboardBase):
    def test_mixed_newest_first_and_capped(self):
        j = self.job("lead", name="Kim")
        JobStageHistory.objects.create(job=j, from_stage=self.s["lead"], to_stage=self.s["estimate"])
        Note.objects.create(job=j, body="Left a voicemail")
        Communication.objects.create(contact=j.primary_contact, job=j, channel="call", direction="in", body="asked about hail", sent_at=timezone.now())
        a = dash.build_dashboard("month").activity
        kinds = [i["kind"] for i in a]
        self.assertEqual(sorted(kinds), ["Call", "Note", "Stage"])
        self.assertEqual(next(i for i in a if i["kind"] == "Stage")["text"], "Lead → Estimate")
        for _ in range(12):
            Note.objects.create(job=j, body="more")
        self.assertEqual(len(dash.build_dashboard("month").activity), dash.ACTIVITY_LIMIT)

    def test_new_job_history_without_from_stage(self):
        j = self.job("lead", name="Kim")
        JobStageHistory.objects.create(job=j, from_stage=None, to_stage=self.s["lead"])
        self.assertEqual(dash.build_dashboard("month").activity[0]["text"], "started in Lead")


class DashboardPageTests(DashboardBase):
    def test_landing_page_is_the_dashboard_and_greets_by_name(self):
        self.boss.first_name = "Sarah"
        self.boss.save()
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, "core/dashboard.html")
        self.assertRegex(r.content.decode(), r"Good (morning|afternoon|evening), Sarah")
        self.assertEqual(reverse("admin:index"), "/app/")

    def test_falls_back_to_username_and_old_index_moved(self):
        self.assertContains(self.client.get("/app/"), ", boss")
        r = self.client.get("/app/apps/")
        self.assertEqual(r.status_code, 200)
        self.assertTemplateNotUsed(r, "core/dashboard.html")

    def test_login_lands_on_dashboard(self):
        self.client.logout()
        r = self.client.post("/app/login/?next=/app/", {"username": "boss", "password": "pw"}, follow=True)
        self.assertTemplateUsed(r, "core/dashboard.html")

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/app/login/", r["Location"])

    def test_shows_numbers_in_dollars(self):
        self.job("estimate", name="A", contract_total_cents=1234500, sold_at=timezone.localdate())
        html = self.client.get("/app/").content.decode()
        self.assertIn("$12,345", html)
        self.assertIn('data-stat="sold"', html)

    def test_range_switch_and_bad_range(self):
        self.assertContains(self.client.get("/app/?range=year"), "so far")
        self.assertEqual(self.client.get("/app/?range=<script>").status_code, 200)
        self.assertNotContains(self.client.get("/app/?range=<script>"), "<script>alert")

    def test_names_are_escaped(self):
        j = self.job("lead", name="<b>Evil</b>")
        Note.objects.create(job=j, body="<script>alert(1)</script>")
        html = self.client.get("/app/").content.decode()
        self.assertNotIn("<b>Evil</b>", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;b&gt;Evil&lt;/b&gt;", html)

    def test_company_name_comes_from_branding(self):
        BrandSettings(company_name="Pauli Roofing").save()
        self.assertContains(self.client.get("/app/"), "Pauli Roofing")

    def test_empty_database_renders(self):
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Nothing scheduled today")


class DashboardPermissionTests(DashboardBase):
    def setUp(self):
        super().setUp()
        j = self.job("estimate", name="Secret Customer", contract_total_cents=777700, sold_at=timezone.localdate())
        self.invoice(j, 123400)

    def test_schedule_only_user_sees_no_money_or_pipeline(self):
        self.limited_user("view_scheduleentry")
        html = self.client.get("/app/").content.decode()
        self.assertIn('id="db-today"', html)
        for hidden in ("$7,777", "db-owed", "db-pipeline", "db-activity", "data-stat="):
            self.assertNotIn(hidden, html)

    def test_job_viewer_without_invoice_rights_sees_no_money(self):
        self.limited_user("view_job")
        html = self.client.get("/app/").content.decode()
        self.assertIn('id="db-pipeline"', html)
        self.assertNotIn("db-owed", html)
        self.assertNotIn("db-history", html)
        self.assertNotIn('data-stat="collected"', html)
        self.assertIn('data-stat="sold"', html)

    def test_money_viewer_sees_collected_and_owed(self):
        self.limited_user("view_job", "view_invoice", "view_payment")
        html = self.client.get("/app/").content.decode()
        self.assertIn("db-owed", html)
        self.assertIn('data-stat="collected"', html)
        self.assertIn("$1,234", html)

    def test_user_with_nothing_gets_friendly_welcome_not_numbers(self):
        self.limited_user()
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("doesn&rsquo;t have any company numbers", html)
        self.assertNotIn("Secret Customer", html)
        self.assertNotIn("data-stat=", html)

    def test_hidden_groups_are_not_queried(self):
        d = dash.build_dashboard("month", schedule=False, pipeline=False, money=False, activity=False, today=TODAY)
        self.assertEqual((d.stats, d.schedule, d.receivables, d.pipeline, d.activity, d.history), ([], None, None, None, [], []))


class MyDayVisitsTests(MyDayBase):
    def ids(self, emp, days=0):
        lo, hi = myday._day_bounds(timezone.localdate() + timedelta(days=days))
        return [e.pk for e, _ in myday.visits_for(emp, lo, hi)]

    def test_crew_members_and_lead_see_the_crews_visits_others_do_not(self):
        v = self.visit()
        for emp in (self.al, self.bo, self.lead):
            self.assertEqual(self.ids(emp), [v.pk])
        self.assertEqual(self.ids(self.cy), [])

    def test_people_named_on_a_visit_replace_the_crew(self):
        v = self.visit(named=[self.al])
        self.assertEqual(self.ids(self.al), [v.pk])
        self.assertEqual(self.ids(self.bo), [])               # crew member not named: not on it
        self.assertEqual(self.ids(self.lead), [])
        extra = self.visit(job=self.job2, crew=None, named=[self.cy])
        self.assertEqual(self.ids(self.cy), [extra.pk])         # works with no crew at all

    def test_today_upcoming_and_cancelled(self):
        today = self.visit()
        self.visit(job=self.job2, days=2, kind="tearoff")
        self.visit(days=9, kind="cleanup")                       # beyond the look-ahead
        gone = self.visit(days=0, kind="inspection", status="cancelled")
        d = myday.build_my_day(self.al)
        self.assertEqual([v["id"] for v in d.today_visits], [today.pk])
        self.assertEqual([[v["kind"] for v in u["visits"]] for u in d.upcoming], [["Tear-off"]])
        self.assertNotIn(gone.pk, [v["id"] for v in d.today_visits])

    def test_card_has_directions_phone_notes_and_teammates(self):
        self.job1.primary_contact.phone = "(501) 555-0142"
        self.job1.primary_contact.save()
        self.job1.site.notes = "Gate code 4411"
        self.job1.site.latitude, self.job1.site.longitude = "35.088100", "-92.442100"
        self.job1.site.save()
        self.visit(notes="Bring the long ladder")
        c = myday.build_my_day(self.al).today_visits[0]
        self.assertEqual((c["customer"], c["tel"], c["site_notes"], c["visit_notes"]), ("Hayes", "5015550142", "Gate code 4411", "Bring the long ladder"))
        self.assertIn("query=35.088100,-92.442100", c["maps_url"])
        self.assertEqual(c["team"], ["Bo Laborer", "Lee Lead"])      # not "Al" himself

    def test_maps_link_falls_back_to_the_address(self):
        self.visit()
        self.assertIn("12+Oak+St", myday.build_my_day(self.al).today_visits[0]["maps_url"])

    def test_hold_follow_ups_appear_and_clear(self):
        from .. import job_status as js
        js.place_hold(self.job1, "insurance", "Adjuster", None, follow_up_owner=self.al, follow_up_on=timezone.localdate())
        rows = myday.build_my_day(self.al).hold_follow_ups
        self.assertEqual([r["job_id"] for r in rows], [self.job1.pk])
        self.assertEqual(myday.build_my_day(self.bo).hold_follow_ups, [])
        self.client.force_login(self.al_user)
        self.assertContains(self.client.get(reverse("myday")), "Your hold follow-ups")
        js.clear_hold(self.job1)
        self.assertEqual(myday.build_my_day(self.al).hold_follow_ups, [])
        self.assertNotContains(self.client.get(reverse("myday")), "Your hold follow-ups")


class MyDayClockTests(MyDayBase):
    def test_clock_in_creates_an_entry_and_saves_no_pay_rate(self):                # pay is kept in QuickBooks, not here
        r = myday.clock_in(self.al, self.job1.pk)
        t = r["entry"]
        self.assertEqual((t.employee, t.job, t.source, t.clock_out, t.hourly_rate_cents), (self.al, self.job1, "clock", None, 0))

    def test_cannot_clock_in_twice_or_on_a_missing_job(self):
        myday.clock_in(self.al, self.job1.pk)
        with self.assertRaisesMessage(myday.ClockError, "Clock out first"):
            myday.clock_in(self.al, self.job2.pk)
        for bad in (None, 999999, "5", True):
            with self.assertRaises(myday.ClockError):
                myday.clock_in(self.bo, bad)

    def test_database_refuses_two_open_entries(self):
        TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=timezone.now())
        from django.db import transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            TimeEntry.objects.create(employee=self.al, job=self.job2, clock_in=timezone.now())
        TimeEntry.objects.create(employee=self.bo, job=self.job1, clock_in=timezone.now())      # someone else is fine

    def test_clock_in_from_todays_visit_starts_it(self):
        v = self.visit()
        r = myday.clock_in(self.al, self.job1.pk, v.pk)
        v.refresh_from_db()
        self.assertEqual((v.status, r["started_visit"], r["entry"].schedule_entry), ("in_progress", True, v))

    def test_clock_in_from_a_future_visit_does_not_start_it(self):
        v = self.visit(days=2)
        myday.clock_in(self.al, self.job1.pk, v.pk)
        v.refresh_from_db()
        self.assertEqual(v.status, "planned")

    def test_visit_must_be_mine_and_match_the_job(self):
        mine = self.visit()
        theirs = self.visit(job=self.job2, crew=self.other_crew)
        with self.assertRaisesMessage(myday.ClockError, "isn't on your schedule"):
            myday.clock_in(self.al, self.job2.pk, theirs.pk)
        with self.assertRaisesMessage(myday.ClockError, "isn't on your schedule"):
            myday.clock_in(self.al, self.job2.pk, mine.pk)            # right visit, wrong job
        self.assertFalse(TimeEntry.objects.exists())

    def test_clock_out_computes_hours(self):
        t0 = timezone.now() - timedelta(hours=8, minutes=30)
        myday.clock_in(self.al, self.job1.pk, now=t0)
        r = myday.clock_out(self.al, 30, now=t0 + timedelta(hours=8, minutes=30))
        self.assertEqual((float(r["entry"].hours), r["entry"].break_minutes), (8.0, 30))
        self.assertIn("8h 00m", r["summary"])

    def test_clock_out_validation(self):
        with self.assertRaisesMessage(myday.ClockError, "not clocked in"):
            myday.clock_out(self.al)
        myday.clock_in(self.al, self.job1.pk)
        for bad in (-1, 241, "30", 1.5, True):
            with self.assertRaises(myday.ClockError):
                myday.clock_out(self.al, bad)
        with self.assertRaisesMessage(myday.ClockError, "longer than"):
            myday.clock_out(self.al, 60)                               # clocked in seconds ago
        self.assertIsNone(myday.open_entry(self.al).clock_out)

    def test_undo_clock_in_and_out_within_the_window(self):
        t = myday.clock_in(self.al, self.job1.pk)["entry"]
        self.assertEqual(myday.undo_clock(self.al, "in", t.pk), "in")
        self.assertFalse(TimeEntry.objects.exists())
        t = myday.clock_in(self.al, self.job1.pk, now=timezone.now() - timedelta(hours=2))["entry"]
        myday.clock_out(self.al, 15)
        self.assertEqual(myday.undo_clock(self.al, "out", t.pk), "out")
        t.refresh_from_db()
        self.assertEqual((t.clock_out, t.break_minutes), (None, 0))
        self.assertIsNone(myday.undo_clock(self.al, "in", 424242))     # already gone: harmless

    def test_undo_windows_ownership_and_source(self):
        old = timezone.now() - timedelta(minutes=30)
        t = myday.clock_in(self.al, self.job1.pk, now=old)["entry"]
        with self.assertRaisesMessage(myday.ClockError, "can't be undone"):
            myday.undo_clock(self.al, "in", t.pk)
        self.assertIsNone(myday.undo_clock(self.bo, "in", t.pk))       # someone else's entry is invisible
        self.assertTrue(TimeEntry.objects.filter(pk=t.pk).exists())
        t.delete()
        manual = TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=timezone.now(), source="manual")
        with self.assertRaisesMessage(myday.ClockError, "time clock"):
            myday.undo_clock(self.al, "in", manual.pk)
        with self.assertRaises(myday.ClockError):
            myday.undo_clock(self.al, "sideways", manual.pk)

    def test_undo_clock_out_refused_when_clocked_in_elsewhere(self):
        t = myday.clock_in(self.al, self.job1.pk, now=timezone.now() - timedelta(hours=1))["entry"]
        myday.clock_out(self.al)
        myday.clock_in(self.al, self.job2.pk)
        with self.assertRaisesMessage(myday.ClockError, "somewhere else"):
            myday.undo_clock(self.al, "out", t.pk)


class MyDayHoursAndStatusTests(MyDayBase):
    def test_week_and_today_totals_include_a_running_clock(self):
        now = timezone.now()
        TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=now - timedelta(hours=10), clock_out=now - timedelta(hours=6), source="clock")
        TimeEntry.objects.create(employee=self.al, job=self.job2, clock_in=now - timedelta(hours=2), source="clock")
        TimeEntry.objects.create(employee=self.bo, job=self.job2, clock_in=now - timedelta(hours=9), clock_out=now - timedelta(hours=1), source="clock")   # not mine
        d = myday.build_my_day(self.al, now=now)
        if timezone.localtime(now - timedelta(hours=10)).date() == timezone.localdate(now):
            self.assertEqual(d.today_total, "6h 00m")
        self.assertTrue(d.clock["open"])
        self.assertEqual(len(d.week), 7)
        self.assertEqual(sum(1 for w in d.week if w["today"]), 1)

    def test_job_picker_lists_todays_jobs_first_and_skips_closed_jobs(self):
        self.visit(job=self.job2)
        done = self.job("paid", name="Closed", address="1 Done Way")
        groups = dict(myday.build_my_day(self.al).job_groups)
        self.assertEqual([j for j, _ in groups["On your schedule today"]], [self.job2.pk])
        self.assertIn(self.job1.pk, [j for j, _ in groups["Other open jobs"]])
        self.assertNotIn(done.pk, [j for g in groups.values() for j, _ in g])

    def test_start_and_finish_my_visit_but_nothing_else(self):
        v = self.visit()
        myday.set_visit_status(self.al, v.pk, "in_progress")
        myday.set_visit_status(self.al, v.pk, "done")
        v.refresh_from_db()
        self.assertEqual(v.status, "done")
        v2 = self.visit(job=self.job2)
        for bad in ("cancelled", "rained_out", "planned", "nonsense"):
            with self.assertRaises(myday.ClockError):
                myday.set_visit_status(self.al, v2.pk, bad)
        theirs = self.visit(job=self.job2, crew=self.other_crew)
        with self.assertRaisesMessage(myday.ClockError, "isn't on your schedule"):
            myday.set_visit_status(self.al, theirs.pk, "done")
        with self.assertRaises(myday.ClockError):
            myday.set_visit_status(self.al, 999999, "done")


class MyDayPageTests(MyDayBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.al_user)

    def test_crew_member_sees_their_day_and_the_sidebar_link(self):
        self.visit(notes="Bring the long ladder")
        r = self.client.get(reverse("myday"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Bring the long ladder")
        self.assertContains(r, 'data-clock="in"')
        self.assertContains(r, reverse("myday"))                      # sidebar entry
        # Arming "Mark done"'s double-tap confirm announces through the toast, not just a silent label swap
        self.assertContains(r, "Tap the button again within 5 seconds to finish this visit.")

    def test_crew_login_lands_on_field_mode_not_an_empty_dashboard(self):
        r = self.client.get("/app/")
        self.assertRedirects(r, reverse("field_mode"))

    def test_login_not_linked_to_an_employee_gets_a_friendly_message(self):
        u = get_user_model().objects.create_user("nolink", password="pw", is_staff=True)
        self.client.force_login(u)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, "isn&rsquo;t linked to an employee")
        self.assertNotContains(self.client.get(reverse("admin:index")), "My day</span>")
        r = self.post("myday_clock", {"action": "in", "job": self.job1.pk})
        self.assertEqual(r.status_code, 403)

    def test_inactive_employee_cannot_use_it(self):
        self.al.active = False
        self.al.save()
        self.assertEqual(self.post("myday_clock", {"action": "in", "job": self.job1.pk}).status_code, 403)

    def test_manager_can_look_at_someones_day_read_only(self):
        self.visit()
        self.client.force_login(self.boss)
        r = self.client.get(reverse("myday") + f"?as={self.al.pk}")
        self.assertContains(r, "Al Laborer&rsquo;s day")
        self.assertContains(r, "read-only")
        self.assertNotContains(r, 'data-clock="in"')
        self.assertNotContains(r, 'data-status=')

    def test_ordinary_crew_member_cannot_peek_at_a_coworker(self):
        self.visit(crew=self.other_crew, notes="SECRET-COWORKER-NOTE")
        r = self.client.get(reverse("myday") + f"?as={self.cy.pk}")
        self.assertNotContains(r, "SECRET-COWORKER-NOTE")
        self.assertNotContains(r, "Cy Other")

    def test_notes_are_escaped(self):
        self.visit(notes="<script>alert(1)</script>")
        self.assertNotContains(self.client.get(reverse("myday")), "<script>alert(1)</script>")

    def test_crew_login_cannot_open_the_rest_of_the_admin(self):
        self.assertEqual(self.client.get(reverse("admin:core_job_changelist")).status_code, 403)
        self.assertEqual(self.client.get(reverse("customer_directory")).status_code, 403)
        self.assertEqual(self.client.get(reverse("visit_list")).status_code, 403)

    def test_clock_endpoints_round_trip_with_undo(self):
        v = self.visit()
        r = self.post("myday_clock", {"action": "in", "job": self.job1.pk, "visit": v.pk}).json()
        self.assertTrue(r["ok"])
        self.assertIn("Visit started", r["summary"])
        self.assertTrue(TimeEntry.objects.filter(employee=self.al, clock_out__isnull=True).exists())
        self.assertFalse(self.post("myday_clock", {"action": "in", "job": self.job1.pk}).json()["ok"])     # already in
        self.assertTrue(self.post("myday_clock", r["undo"]).json()["ok"])
        self.assertFalse(TimeEntry.objects.exists())
        self.assertFalse(self.post("myday_clock", {"action": "bogus"}).json()["ok"])

    def test_clock_out_endpoint_and_visit_endpoint(self):
        v = self.visit()
        TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=timezone.now() - timedelta(hours=3), source="clock")
        out = self.post("myday_clock", {"action": "out", "break_minutes": 30}).json()
        self.assertTrue(out["ok"])
        self.assertEqual(TimeEntry.objects.get().break_minutes, 30)
        self.assertTrue(self.post("myday_visit", {"visit": v.pk, "status": "in_progress"}).json()["ok"])
        self.assertFalse(self.post("myday_visit", {"visit": v.pk, "status": "cancelled"}).json()["ok"])
        v.refresh_from_db()
        self.assertEqual(v.status, "in_progress")

    def test_endpoints_need_login_post_and_json(self):
        self.assertEqual(self.client.get(reverse("myday_clock")).status_code, 405)
        self.assertEqual(self.client.get(reverse("myday_visit")).status_code, 405)
        bad = self.client.post(reverse("myday_clock"), "not json", content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.post(reverse("myday_clock"), "{}", content_type="application/json").status_code, 302)

    def test_a_visit_change_is_written_to_the_history(self):
        from django.contrib.admin.models import LogEntry
        v = self.visit()
        self.post("myday_visit", {"visit": v.pk, "status": "in_progress"})
        self.assertTrue(LogEntry.objects.filter(object_id=str(v.pk), change_message__contains="My day").exists())


class MyDayDashboardTests(MyDayBase):
    def test_manager_dashboard_shows_who_is_clocked_in(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get("/app/"), "Nobody is clocked in right now")
        myday.clock_in(self.al, self.job1.pk)
        r = self.client.get("/app/")
        self.assertContains(r, "Al Laborer")
        self.assertContains(r, 'id="db-clocked"')

    def test_clocked_in_card_hidden_without_time_entry_permission(self):
        from django.contrib.auth.models import Permission
        u = get_user_model().objects.create_user("sched", password="pw", is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename="view_scheduleentry"))
        self.client.force_login(u)
        self.assertNotContains(self.client.get("/app/"), 'id="db-clocked"')


class DashboardCardLinkTests(DashboardBase):
    def setUp(self):
        super().setUp()
        today = timezone.localdate()
        self.recent = self.job("contracted", name="Recent Buyer", address="1 New St", contract_total_cents=500000, sold_at=today, completed_at=today)
        self.old = self.job("paid", name="Old Buyer", address="2 Old St", contract_total_cents=300000, sold_at=today - timedelta(days=200), completed_at=today - timedelta(days=190))
        Job.objects.filter(pk=self.old.pk).update(created_at=timezone.now() - timedelta(days=200))
        Contact.objects.filter(pk=self.old.primary_contact_id).update(created_at=timezone.now() - timedelta(days=200))
        self.inv = self.invoice(self.recent, 500000, paid=200000)
        self.inv.payments.update(received_at=today)
        self.page = self.client.get(reverse("dashboard")).context

    def url_of(self, key):
        return next(s.url for s in self.page["d"].stats if s.key == key)

    def names_on(self, url):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, url)
        return r.content.decode()

    def test_every_stat_card_has_a_link_that_opens_and_filters(self):
        for key in ("sold", "jobs_sold", "completed", "new_jobs"):
            html = self.names_on(self.url_of(key))
            self.assertIn("1 New St", html, key)
            self.assertNotIn("2 Old St", html, key)
        html = self.names_on(self.url_of("new_customers"))
        self.assertIn("Recent Buyer", html)
        self.assertNotIn("Old Buyer", html)
        old_inv = self.invoice(self.old, 300000, paid=300000)
        old_inv.payments.update(received_at=timezone.localdate() - timedelta(days=150))
        html = self.names_on(self.url_of("collected"))
        self.assertIn(reverse("admin:core_invoice_change", args=[self.inv.pk]), html)
        self.assertNotIn(reverse("admin:core_invoice_change", args=[old_inv.pk]), html)

    def test_money_cards_link_to_the_unpaid_and_draft_pages(self):
        urls = self.page["d"].owed_urls
        self.assertEqual(self.client.get(urls["owed"]).status_code, 200)
        self.assertEqual(self.client.get(urls["overdue"]).status_code, 200)
        self.assertEqual(self.client.get(urls["drafts"]).status_code, 200)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertEqual(html.count('class="db-stretch"'), 9)         # six results cards and three money cards

    def test_no_links_to_pages_the_viewer_cannot_open(self):
        self.limited_user("view_scheduleentry", "view_property")
        ctx = self.client.get(reverse("dashboard")).context
        self.assertTrue(all(not s.url for s in ctx["d"].stats))
        self.assertTrue(all(not r["url"] for r in ctx["d"].stages))
        self.assertNotContains(self.client.get(reverse("dashboard")), 'class="db-stretch"')

    def test_pipeline_stage_rows_open_the_jobs_list_for_that_stage(self):
        rows = self.page["d"].stages
        self.assertTrue(rows)
        row = next(r for r in rows if r["count"])
        self.assertIn(f"stage__id__exact={row['id']}", row["url"])
        html = self.names_on(row["url"])
        self.assertIn("Recent Buyer", html)
        self.assertContains(self.client.get(reverse("dashboard")), f'href="{row["url"]}"'.replace("&", "&amp;"))


class DashboardRightNowLinkTests(DashboardScheduleTests):
    def test_right_now_facts_and_names_link_through(self):
        v = self.visit(0, assigned_crew=self.crew)
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, 'id="db-today-count"')
        self.assertContains(r, 'id="db-week-count"')
        self.assertContains(r, f'href="{reverse("admin:core_job_change", args=[self.j.pk])}">Hayes</a>')
        self.assertEqual(self.client.get(r.context["links"]["week"]).status_code, 200)

    def test_estimates_waiting_links_to_the_sent_list(self):
        from core.models import Estimate
        self.visit(0, assigned_crew=self.crew)
        Estimate.objects.create(job=self.j, status="sent")
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, 'id="db-estimates-waiting"')
        self.assertEqual(self.client.get(r.context["links"]["estimates"]).status_code, 200)

    def test_limited_login_gets_no_job_or_estimate_links(self):
        self.visit(0, assigned_crew=self.crew)
        self.limited_user("view_scheduleentry", "view_property")
        r = self.client.get(reverse("dashboard"))
        self.assertNotContains(r, f'href="{reverse("admin:core_job_change", args=[self.j.pk])}">Hayes</a>')
        self.assertEqual(r.context["links"]["estimates"], "")

    def test_clocked_in_rows_link_to_the_job(self):
        emp = Employee.objects.create(name="Al Crew")
        TimeEntry.objects.create(employee=emp, job=self.j, clock_in=timezone.now())
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, f'href="{reverse("admin:core_job_change", args=[self.j.pk])}">')
        self.assertContains(r, "open time entries")


class MyWorkTests(DashboardBase):
    """r92: the My work page shows a sales rep or project manager only their own jobs."""
    def setUp(self):
        super().setUp()
        from ..models import Employee, Estimate, EstimateLine
        self.Employee, self.Estimate, self.EstimateLine = Employee, Estimate, EstimateLine
        self.rep = self.person("rep", "Riley Rep", "sales")
        self.pm = self.person("pm", "Pat Manager", "pm")
        self.mine_sales = self.job("estimate", name="Sam Sold", address="1 Rep St", sales_rep=self.rep)
        self.mine_pm = self.job("scheduled", name="Pam Managed", address="2 PM St", project_manager=self.pm, contract_total_cents=800000)
        self.other = self.job("estimate", name="Olly Other", address="3 Other St")
        self.url = reverse("my_work")

    def person(self, username, name, role):
        u = get_user_model().objects.create_user(username, password="pw", is_staff=True)
        emp = self.Employee.objects.create(name=name, role=role, user=u)
        roles.sync_user(u, role)
        return emp

    def as_(self, username):
        self.client.force_login(get_user_model().objects.get(username=username))
        return self.client.get(self.url)

    def test_rep_sees_only_their_own_jobs(self):
        html = self.as_("rep").content.decode()
        self.assertIn("Sam Sold", html)
        self.assertNotIn("Pam Managed", html)
        self.assertNotIn("Olly Other", html)

    def test_pm_sees_their_jobs_and_next_visit_and_visits_this_week(self):
        ScheduleEntry.objects.create(job=self.mine_pm, kind="install", starts_at=timezone.now() + timedelta(days=2), ends_at=timezone.now() + timedelta(days=2, hours=8))
        ScheduleEntry.objects.create(job=self.other, kind="install", starts_at=timezone.now() + timedelta(days=2), ends_at=timezone.now() + timedelta(days=2, hours=8))
        html = self.as_("pm").content.decode()
        self.assertIn("Pam Managed", html)
        self.assertIn("Next visit", html)
        self.assertIn("Visits in the next 7 days", html)
        self.assertEqual(html.count("Install"), 1)       # only their own visit

    def test_finished_and_lost_jobs_are_not_listed_as_open(self):
        self.job("lost", name="Lost Lou", address="4 L St", sales_rep=self.rep)
        self.job("paid", name="Paid Pia", address="5 P St", sales_rep=self.rep)
        html = self.as_("rep").content.decode()
        self.assertNotIn("Lost Lou", html)
        self.assertNotIn("Paid Pia", html)

    def test_waiting_estimates_and_sold_this_month(self):
        e = self.Estimate.objects.create(job=self.mine_sales, version=1, status="sent", sent_at=timezone.now() - timedelta(days=6))
        self.EstimateLine.objects.create(estimate=e, description="Roof", quantity=1, unit_price_cents=700000)
        won_job = self.job("contracted", name="Wendy Won", address="6 W St", sales_rep=self.rep)
        w = self.Estimate.objects.create(job=won_job, version=1, status="accepted", accepted_at=timezone.now(), accepted_total_cents=1200000)
        self.EstimateLine.objects.create(estimate=w, description="Roof", quantity=1, unit_price_cents=1200000)
        d = mw.build(self.rep, estimates_on=True)
        self.assertEqual([r["customer"] for r in d["waiting"]], ["Sam Sold"])
        self.assertEqual((d["won"]["n"], d["won"]["value"]), (1, "$12,000.00"))
        self.assertIn("Estimates waiting on an answer", self.as_("rep").content.decode())

    def test_unpaid_invoices_on_my_jobs_only(self):
        mine = Invoice.objects.create(job=self.mine_pm, kind="final", status="sent")
        InvoiceLine.objects.create(invoice=mine, description="Roof", quantity=1, unit_price_cents=500000)
        theirs = Invoice.objects.create(job=self.other, kind="final", status="sent")
        InvoiceLine.objects.create(invoice=theirs, description="Roof", quantity=1, unit_price_cents=900000)
        d = mw.build(self.pm, money=True)
        self.assertEqual([r["customer"] for r in d["unpaid"]["rows"]], ["Pam Managed"])
        self.assertEqual(d["unpaid"]["total"], "$5,000.00")

    def test_sections_the_login_may_not_see_are_left_out(self):
        u = get_user_model().objects.create_user("narrow", password="pw", is_staff=True)
        self.Employee.objects.create(name="Narrow", role="pm", user=u)
        u.groups.clear()                 # linking an employee gives the role's group; take it away to test a narrow login
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=["view_job"]))
        self.client.force_login(u)
        html = self.client.get(self.url).content.decode()
        for gone in ("mw-visits", "mw-waiting", "mw-unpaid"):
            self.assertNotIn(f'id="{gone}"', html)
        self.assertIn('id="mw-jobs"', html)

    def test_crew_lead_goes_to_my_day_and_unlinked_login_sees_a_note(self):
        lead = self.person("lead", "Lee Lead", "crew_lead")
        self.client.force_login(lead.user)
        self.assertRedirects(self.client.get(self.url), reverse("myday"), fetch_redirect_response=False)
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(self.url), "not linked to an employee")

    def test_sidebar_link_only_for_linked_people_who_see_jobs(self):
        self.assertIn(self.url, self.as_("rep").content.decode())
        self.client.force_login(self.boss)
        self.assertNotIn(f'href="{self.url}"', self.client.get(reverse("dashboard")).content.decode())


class StatGridTests(__import__("django.test", fromlist=["x"]).SimpleTestCase):
    def test_stat_cards_sit_three_across(self):
        from django.template.loader import get_template
        src = get_template("core/dashboard.html").template.source
        self.assertIn("#db-stats { grid-template-columns: repeat(3, minmax(0, 1fr)); }", src)
