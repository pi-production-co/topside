"""Tests: claims corrections."""
# ruff: noqa
from .common import (
    CLAIM_TODAY,
    ClaimBase,
    CorrectionBase,
    InsuranceClaim,
    Invoice,
    Job,
    Note,
    Payment,
    PipelineTestBase,
    TestCase,
    TimeCorrection,
    TimeEntry,
    _json,
    att,
    claimmod,
    cm,
    corr,
    dash,
    date,
    get_user_model,
    hcp,
    ins,
    iso_local,
    reverse,
    roles,
    timedelta,
    timezone,
)


class CorrectionRequestTests(CorrectionBase):
    def test_fix_request_leaves_the_real_entry_alone(self):
        c = self.fix()
        self.assertEqual(c.status, "pending")
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.clock_out, self.cout.replace(second=self.entry.clock_out.second, microsecond=self.entry.clock_out.microsecond))
        self.assertEqual(c.old_clock_out, self.entry.clock_out)

    def test_cannot_fix_someone_elses_entry_or_an_open_one(self):
        with self.assertRaises(corr.CorrectionError):
            self.fix(emp=self.bo)
        open_ = TimeEntry.objects.create(employee=self.bo, job=self.job1, clock_in=self.now - timedelta(hours=2))
        with self.assertRaises(corr.CorrectionError) as cm:
            self.fix(emp=self.bo, entry_id=open_.pk)
        self.assertIn("Clock out first", str(cm.exception))

    def test_validation(self):
        bad = [
            dict(clock_out=iso_local(self.cin - timedelta(hours=1))),             # finish before start
            dict(clock_out=iso_local(self.now + timedelta(hours=3))),             # in the future
            dict(clock_out=iso_local(self.cin + timedelta(hours=25))),            # shift over 24 h
            dict(break_minutes=9999), dict(break_minutes=True), dict(break_minutes=-1),
            dict(reason="  "), dict(clock_in="nonsense"), dict(clock_in=""),
            dict(clock_out=iso_local(self.cout)),                                  # unchanged
        ]
        for kw in bad:
            with self.subTest(kw=kw), self.assertRaises(corr.CorrectionError):
                self.fix(**kw)
        self.assertEqual(TimeCorrection.objects.count(), 0)

    def test_break_longer_than_shift_and_too_old(self):
        with self.assertRaises(corr.CorrectionError):
            self.fix(clock_out=iso_local(self.cin + timedelta(minutes=20)), break_minutes=60)
        old = TimeEntry.objects.create(employee=self.al, job=self.job1, clock_in=self.now - timedelta(days=30, hours=8), clock_out=self.now - timedelta(days=30))
        with self.assertRaises(corr.CorrectionError):
            self.fix(entry_id=old.pk, clock_in=iso_local(old.clock_in), clock_out=iso_local(old.clock_out + timedelta(hours=1)))

    def test_overlap_with_another_entry_is_refused(self):
        TimeEntry.objects.create(employee=self.al, job=self.job2, clock_in=self.cout + timedelta(minutes=30), clock_out=self.cout + timedelta(hours=3))
        with self.assertRaises(corr.CorrectionError):
            self.fix()                                                           # new finish runs into it

    def test_one_waiting_request_per_entry_and_withdraw(self):
        c = self.fix()
        with self.assertRaises(corr.CorrectionError):
            self.fix(clock_out=iso_local(self.cout + timedelta(hours=2)))
        corr.withdraw(self.al, c.pk)
        with self.assertRaises(corr.CorrectionError):
            corr.withdraw(self.al, c.pk)                                         # already withdrawn
        self.fix(clock_out=iso_local(self.cout + timedelta(hours=2)))            # now allowed again
        with self.assertRaises(corr.CorrectionError):
            corr.withdraw(self.bo, c.pk)

    def test_add_a_missed_shift(self):
        a, b = self.now - timedelta(days=1, hours=9), self.now - timedelta(days=1, hours=1)
        c = corr.request_add(self.al, self.job2.pk, iso_local(a), iso_local(b), 30, "Phone died", now=self.now)
        self.assertIsNone(c.time_entry)
        self.assertEqual(TimeEntry.objects.filter(job=self.job2).count(), 0)
        with self.assertRaises(corr.CorrectionError):
            corr.request_add(self.al, self.job2.pk, iso_local(a), iso_local(b), 30, "Phone died", now=self.now)    # duplicate
        with self.assertRaises(corr.CorrectionError):
            corr.request_add(self.al, 99999, iso_local(a), iso_local(b), 30, "x", now=self.now)


class CorrectionDecisionTests(CorrectionBase):
    def test_approve_applies_times_and_approves_hours(self):
        c = self.fix()
        corr.decide(c.pk, self.boss, "approve", "ok", now=self.now)
        self.entry.refresh_from_db()
        self.assertEqual(iso_local(self.entry.clock_out), iso_local(self.cout + timedelta(hours=1)))
        self.assertIsNotNone(self.entry.approved_at)
        c.refresh_from_db()
        self.assertEqual((c.status, c.decided_by, c.decision_note), ("approved", self.boss, "ok"))
        with self.assertRaises(corr.CorrectionError):
            corr.decide(c.pk, self.boss, "deny", now=self.now)                   # already decided

    def test_deny_changes_nothing(self):
        c = self.fix()
        corr.decide(c.pk, self.boss, "deny", now=self.now)
        self.entry.refresh_from_db()
        self.assertEqual(iso_local(self.entry.clock_out), iso_local(self.cout))
        self.assertIsNone(self.entry.approved_at)

    def test_approving_a_missed_shift_creates_an_approved_manual_entry(self):
        a, b = self.now - timedelta(days=1, hours=9), self.now - timedelta(days=1, hours=1)
        c = corr.request_add(self.al, self.job2.pk, iso_local(a), iso_local(b), 0, "Phone died", now=self.now)
        corr.decide(c.pk, self.boss, "approve", now=self.now)
        e = TimeEntry.objects.get(job=self.job2)
        self.assertEqual((e.employee, e.source), (self.al, "manual"))
        self.assertIsNotNone(e.approved_at)
        self.assertEqual(e.hourly_rate_cents, 0)                                   # no pay rate is saved: pay is kept in QuickBooks

    def test_approval_rechecks_overlap_and_open_entry(self):
        c = self.fix()
        TimeEntry.objects.create(employee=self.al, job=self.job2, clock_in=self.cout + timedelta(minutes=30), clock_out=self.cout + timedelta(hours=3))
        with self.assertRaises(corr.CorrectionError):
            corr.decide(c.pk, self.boss, "approve", now=self.now)
        c.refresh_from_db()
        self.assertEqual(c.status, "pending")

    def test_bad_decision_word(self):
        c = self.fix()
        with self.assertRaises(corr.CorrectionError):
            corr.decide(c.pk, self.boss, "maybe")


class CorrectionPageTests(CorrectionBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.al_user)

    def test_my_day_endpoint_fix_add_withdraw(self):
        r = self.post("myday_correction", {"action": "fix", "entry": self.entry.pk, "clock_in": iso_local(self.cin),
                                           "clock_out": iso_local(self.cout + timedelta(hours=1)), "break_minutes": 30, "reason": "late out"}).json()
        self.assertTrue(r["ok"], r)
        r2 = self.post("myday_correction", {"action": "withdraw", "id": r["id"]}).json()
        self.assertTrue(r2["ok"])
        self.assertFalse(self.post("myday_correction", {"action": "fix", "entry": self.entry.pk}).json()["ok"])
        self.assertFalse(self.post("myday_correction", {"action": "zap"}).json()["ok"])
        self.assertEqual(self.client.get(reverse("myday_correction")).status_code, 405)

    def test_my_day_shows_panel_with_fixable_entries(self):
        html = self.client.get(reverse("myday")).content.decode()
        self.assertIn("data-correction-url", html)
        self.assertIn(iso_local(self.cout), html)

    def test_unlinked_login_cannot_post(self):
        u = get_user_model().objects.create_user("nolink", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.post("myday_correction", {"action": "withdraw", "id": 1}).status_code, 403)

    def test_office_page_permissions_and_decide(self):
        c = self.fix()
        self.assertEqual(self.client.get(reverse("time_corrections")).status_code, 403)     # crew can't see it
        self.assertEqual(self.post("time_correction_decide", {"id": c.pk, "decision": "approve"}).status_code, 403)
        self.client.force_login(self.boss)
        html = self.client.get(reverse("time_corrections")).content.decode()
        self.assertIn("Al Laborer", html)
        self.assertIn("Forgot to clock out", html)
        self.assertIn("Click the button again within 4 seconds to deny this request.", html)   # the "Deny" double-tap confirm announces through the toast
        r = self.post("time_correction_decide", {"id": c.pk, "decision": "approve"}).json()
        self.assertTrue(r["ok"])
        self.assertFalse(self.post("time_correction_decide", {"id": c.pk, "decision": "approve"}).json()["ok"])
        self.assertIn("Already decided", self.client.get(reverse("time_corrections")).content.decode())

    def test_script_in_reason_is_escaped(self):
        self.fix(reason="<script>alert(1)</script>")
        self.client.force_login(self.boss)
        html = self.client.get(reverse("time_corrections")).content.decode()
        self.assertNotIn("<script>alert(1)", html)

    def test_needs_attention_item_only_for_approvers(self):
        self.fix()
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(reverse("admin:index")), "time corrections" if False else reverse("time_corrections"))
        d = dash.build_dashboard("month", today=timezone.localdate())
        base = dict(schedule=False, pipeline=False, money=False, time_clock=False, now=self.now)
        keys = {i["key"] for i in att.build_attention(d, corrections=True, **base)}
        self.assertIn("time_corrections", keys)
        keys = {i["key"] for i in att.build_attention(d, corrections=False, **base)}
        self.assertNotIn("time_corrections", keys)


class ClaimFiguresTests(ClaimBase):
    def fig(self, c):
        return claimmod.figures(c, list(c.amounts.all()), 0)

    def test_rcv_is_initial_plus_supplements_and_pays_minus_deductible(self):
        c = self.claim(deductible_cents=100000)
        self.amount(c, "initial_rcv", 1000000)
        self.amount(c, "initial_acv", 700000)
        self.amount(c, "supplement", 150000, date(2026, 10, 5))
        f = self.fig(c)
        self.assertEqual((f["rcv"], f["acv"], f["holdback"], f["expected"]), (1150000, 700000, 450000, 1050000))

    def test_final_rcv_replaces_the_running_total(self):
        c = self.claim()
        self.amount(c, "initial_rcv", 1000000)
        self.amount(c, "supplement", 150000)
        self.amount(c, "final_rcv", 1300000, date(2026, 10, 9))
        self.assertEqual(self.fig(c)["rcv"], 1300000)

    def test_explicit_holdback_beats_the_difference(self):
        c = self.claim()
        self.amount(c, "initial_rcv", 1000000)
        self.amount(c, "initial_acv", 700000)
        self.amount(c, "depreciation", 250000)
        self.assertEqual(self.fig(c)["holdback"], 250000)

    def test_no_amounts_means_unknown_not_zero(self):
        f = self.fig(self.claim())
        self.assertEqual((f["rcv"], f["expected"], f["to_come"]), (None, None, None))

    def test_deductible_larger_than_rcv_never_goes_negative(self):
        c = self.claim(deductible_cents=500000)
        self.amount(c, "initial_rcv", 300000)
        self.assertEqual(self.fig(c)["expected"], 0)

    def test_denied_claim_expects_nothing(self):
        c = self.claim(status="denied")
        self.amount(c, "initial_rcv", 1000000)
        self.assertEqual(self.fig(c)["to_come"], 0)

    def test_money_received_counts_only_insurance_checks(self):
        c = self.claim(deductible_cents=100000)
        self.amount(c, "initial_rcv", 1000000)
        self.insurer_check(c, 600000)
        inv = Invoice.objects.create(job=c.job, status="sent")
        Payment.objects.create(invoice=inv, method="card", amount_cents=100000, received_at=CLAIM_TODAY)   # the customer's deductible
        r = self.row()
        self.assertEqual((r["fig"]["paid"], r["fig"]["to_come"]), (600000, 300000))

    def test_overpayment_leaves_zero_to_come(self):
        c = self.claim()
        self.amount(c, "initial_rcv", 100000)
        self.insurer_check(c, 150000)
        self.assertEqual(self.row()["fig"]["to_come"], 0)


class ClaimStateTests(ClaimBase):
    def test_follow_up_states(self):
        c = self.claim()
        T = CLAIM_TODAY
        for when, want in [(None, "none"), (T - timedelta(days=1), "overdue"), (T, "today"), (T + timedelta(days=3), "soon")]:
            c.next_follow_up = when
            self.assertEqual(claimmod.follow_up_state(c, T), want)

    def test_closed_claim_has_no_follow_up_state(self):
        c = self.claim(status="closed", next_follow_up=CLAIM_TODAY - timedelta(days=5))
        self.assertEqual(claimmod.follow_up_state(c, CLAIM_TODAY), "none")

    def test_quiet_after_two_weeks_without_contact(self):
        c = self.claim(filed_on=CLAIM_TODAY - timedelta(days=30))
        self.assertTrue(claimmod.is_quiet(c, CLAIM_TODAY))
        c.last_contact_on = CLAIM_TODAY - timedelta(days=13)
        self.assertFalse(claimmod.is_quiet(c, CLAIM_TODAY))
        c.last_contact_on = CLAIM_TODAY - timedelta(days=14)
        self.assertTrue(claimmod.is_quiet(c, CLAIM_TODAY))

    def test_a_future_follow_up_stops_it_being_quiet_but_an_overdue_one_does_not(self):
        c = self.claim(filed_on=CLAIM_TODAY - timedelta(days=30), next_follow_up=CLAIM_TODAY + timedelta(days=2))
        self.assertFalse(claimmod.is_quiet(c, CLAIM_TODAY))
        c.next_follow_up = CLAIM_TODAY - timedelta(days=2)
        self.assertTrue(claimmod.is_quiet(c, CLAIM_TODAY))

    def test_closed_and_denied_claims_are_never_quiet(self):
        for st in ("closed", "denied"):
            c = self.claim(name=st, address=st, status=st, filed_on=CLAIM_TODAY - timedelta(days=90))
            self.assertFalse(claimmod.is_quiet(c, CLAIM_TODAY))


class ClaimBuildTests(ClaimBase):
    def test_groups_and_counts(self):
        self.claim(name="A", address="1", status="filed")
        self.claim(name="B", address="2", status="approved")
        self.claim(name="C", address="3", status="denied")
        self.claim(name="D", address="4", status="closed")
        self.assertEqual(len(self.build(group="open")["rows"]), 2)
        d = self.build(group="all")
        self.assertEqual(len(d["rows"]), 4)
        self.assertEqual(d["counts"], {"open": 2, "denied": 1, "closed": 1, "all": 4})
        self.assertEqual(self.build(group="nonsense")["group"], "open")

    def test_most_urgent_first(self):
        self.claim(name="Later", address="1", next_follow_up=CLAIM_TODAY + timedelta(days=5), filed_on=CLAIM_TODAY)
        self.claim(name="Overdue", address="2", next_follow_up=CLAIM_TODAY - timedelta(days=2), filed_on=CLAIM_TODAY)
        self.claim(name="Today", address="3", next_follow_up=CLAIM_TODAY, filed_on=CLAIM_TODAY)
        self.claim(name="Nothing", address="4", filed_on=CLAIM_TODAY)
        names = [r["job"].primary_contact.name for r in self.build()["rows"]]
        self.assertEqual(names, ["Overdue", "Today", "Later", "Nothing"])

    def test_carrier_and_search_filters(self):
        self.claim(name="Hayes", address="1", carrier="State Farm", claim_number="SF-1")
        self.claim(name="Lee", address="2", carrier="Allstate", claim_number="AL-9")
        self.assertEqual([r["claim"].carrier for r in self.build(carrier="allstate")["rows"]], ["Allstate"])
        self.assertEqual([r["job"].primary_contact.name for r in self.build(search="sf-1")["rows"]], ["Hayes"])
        self.assertEqual(self.build()["carriers"], ["Allstate", "State Farm"])

    def test_tiles_sum_only_open_claims(self):
        a = self.claim(name="A", address="1", deductible_cents=100000, next_follow_up=CLAIM_TODAY)
        self.amount(a, "initial_rcv", 1000000)
        self.amount(a, "initial_acv", 800000)
        self.claim(name="NoMoney", address="2")
        d = self.claim(name="D", address="3", status="denied")
        self.amount(d, "initial_rcv", 999999)
        t = self.build(group="all")["tiles"]
        self.assertEqual((t["open"], t["to_come"], t["holdback"], t["due"], t["missing"]), (2, 900000, 200000, 1, 1))

    def test_attention_counts(self):
        self.claim(name="A", address="1", next_follow_up=CLAIM_TODAY - timedelta(days=1), filed_on=CLAIM_TODAY)
        self.claim(name="B", address="2", filed_on=CLAIM_TODAY - timedelta(days=40))
        self.claim(name="C", address="3", status="closed", next_follow_up=CLAIM_TODAY - timedelta(days=1))
        self.assertEqual(claimmod.attention_counts(CLAIM_TODAY), (1, 1))


class ClaimActionTests(ClaimBase):
    def test_status_change_and_closing_clears_follow_up(self):
        c = self.claim(next_follow_up=CLAIM_TODAY, follow_up_note="Ask")
        claimmod.set_status(c.pk, "closed")
        c.refresh_from_db()
        self.assertEqual((c.status, c.next_follow_up, c.follow_up_note), ("closed", None, ""))
        with self.assertRaises(claimmod.ClaimError):
            claimmod.set_status(c.pk, "bogus")

    def test_follow_up_set_clear_and_bad_date(self):
        c = self.claim()
        claimmod.set_follow_up(c.pk, "2026-10-20", "  Ask  about   supplement ")
        c.refresh_from_db()
        self.assertEqual((c.next_follow_up, c.follow_up_note), (date(2026, 10, 20), "Ask about supplement"))
        claimmod.set_follow_up(c.pk, "", "leftover")
        c.refresh_from_db()
        self.assertEqual((c.next_follow_up, c.follow_up_note), (None, ""))
        for bad in ("tomorrow", 5, "2026-13-40"):
            with self.assertRaises(claimmod.ClaimError):
                claimmod.set_follow_up(c.pk, bad)

    def test_log_contact_updates_claim_and_adds_job_note(self):
        c = self.claim(next_follow_up=CLAIM_TODAY - timedelta(days=1))
        claimmod.log_contact(c.pk, self.boss, "Adjuster approved the supplement", "2026-10-22", "Check for the check", now=CLAIM_TODAY)
        c.refresh_from_db()
        self.assertEqual((c.last_contact_on, c.next_follow_up, c.follow_up_note), (CLAIM_TODAY, date(2026, 10, 22), "Check for the check"))
        note = Note.objects.get(job=c.job)
        self.assertEqual(note.body, "Insurance (State Farm): Adjuster approved the supplement")
        self.assertEqual(note.author, self.boss)

    def test_log_contact_without_next_date_clears_old_follow_up_and_needs_text(self):
        c = self.claim(next_follow_up=CLAIM_TODAY)
        with self.assertRaises(claimmod.ClaimError):
            claimmod.log_contact(c.pk, self.boss, "   ")
        claimmod.log_contact(c.pk, self.boss, "Left a voicemail", now=CLAIM_TODAY)
        c.refresh_from_db()
        self.assertIsNone(c.next_follow_up)

    def test_failed_contact_log_leaves_nothing_behind(self):
        c = self.claim()
        with self.assertRaises(claimmod.ClaimError):
            claimmod.log_contact(c.pk, self.boss, "x" * 600)
        self.assertFalse(Note.objects.exists())

    def test_add_amount_parses_dollars(self):
        c = self.claim()
        for text, cents_ in [("12500", 1250000), ("$12,500.50", 1250050), (" 99.999 ", 10000)]:
            _, row = claimmod.add_amount(c.pk, "supplement", text)
            self.assertEqual(row.amount_cents, cents_)
        for bad in ("", "abc", "0", "-5", "NaN", "Infinity", "9" * 15, True, None):
            with self.assertRaises(claimmod.ClaimError, msg=repr(bad)):
                claimmod.add_amount(c.pk, "supplement", bad)
        with self.assertRaises(claimmod.ClaimError):
            claimmod.add_amount(c.pk, "bogus", "5")

    def test_missing_claim_is_a_friendly_error(self):
        with self.assertRaises(claimmod.ClaimError):
            claimmod.set_status(999999, "filed")


class ClaimPageTests(ClaimBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("claims_tracker")
        self.act = reverse("claims_act")
        self.c = self.claim(name="Pat Hayes", address="1 Main", claim_number="SF-123", adjuster_name="Dana Adjuster",
                            adjuster_phone="501-555-0100", deductible_cents=100000)
        self.amount(self.c, "initial_rcv", 1000000)

    def post(self, **body):
        return self.client.post(self.act, _json.dumps({"claim": self.c.pk, **body}), content_type="application/json")

    def test_page_shows_claim_numbers_and_phone_link(self):
        html = self.client.get(self.url).content.decode()
        for want in ("Pat Hayes", "SF-123", "$10,000.00", "$9,000.00", "tel:501-555-0100", reverse("admin:core_job_change", args=[self.c.job.pk])):
            self.assertIn(want, html)

    def test_page_filters_and_empty_state(self):
        self.assertIn("No claims match", self.client.get(self.url + "?q=zzz").content.decode())
        self.assertIn("Pat Hayes", self.client.get(self.url + "?show=all&carrier=State+Farm").content.decode())
        self.assertEqual(self.client.get(self.url + "?show=%00&carrier=%00&q=%00").status_code, 200)

    def test_actions_through_the_endpoint(self):
        self.assertTrue(self.post(action="status", status="approved").json()["ok"])
        self.assertTrue(self.post(action="follow_up", date="2026-10-30", note="Call").json()["ok"])
        self.assertTrue(self.post(action="amount", kind="supplement", dollars="500").json()["ok"])
        self.assertTrue(self.post(action="contact", what="Spoke with Dana").json()["ok"])
        self.c.refresh_from_db()
        self.assertEqual(self.c.status, "approved")
        self.assertEqual(self.c.amounts.count(), 2)
        self.assertEqual(Note.objects.filter(job=self.c.job).count(), 1)

    def test_bad_requests_get_clear_errors_not_crashes(self):
        for body in ({"action": "nope"}, {"action": "status", "status": "x"}, {"action": "amount", "kind": "supplement", "dollars": "x"}):
            r = self.post(**body)
            self.assertEqual(r.status_code, 400)
            self.assertFalse(r.json()["ok"])
        for raw in ("not json", "[]", '{"claim": "1", "action": "status"}', '{"claim": true, "action": "status"}'):
            self.assertEqual(self.client.post(self.act, raw, content_type="application/json").status_code, 400)
        self.assertEqual(self.client.get(self.act).status_code, 405)

    def test_viewers_see_the_page_but_cannot_change_anything(self):
        self.limited_user("view_insuranceclaim", "view_job", "view_contact", "view_property")
        html = self.client.get(self.url).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertNotIn("Log a call", html)
        self.assertNotIn("<details", html)
        self.assertEqual(self.post(action="status", status="closed").status_code, 403)
        self.c.refresh_from_db()
        self.assertEqual(self.c.status, "filed")

    def test_editors_without_note_or_amount_permission_are_stopped_per_action(self):
        self.limited_user("view_insuranceclaim", "change_insuranceclaim", "view_job", "view_contact", "view_property")
        html = self.client.get(self.url).content.decode()
        self.assertNotIn("Log a call", html)
        self.assertNotIn("Add amount", html)
        self.assertEqual(self.post(action="contact", what="hi").status_code, 403)
        self.assertEqual(self.post(action="amount", kind="supplement", dollars="5").status_code, 403)
        self.assertTrue(self.post(action="follow_up", date="2026-10-30").json()["ok"])

    def test_people_without_claim_access_get_403_and_no_sidebar_entry(self):
        self.limited_user("view_job")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post(action="status", status="closed").status_code, 403)

    def test_anonymous_goes_to_sign_in(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.post(self.act, "{}", content_type="application/json").status_code, 302)

    def test_dashboard_lists_due_follow_ups(self):
        InsuranceClaim.objects.filter(pk=self.c.pk).update(next_follow_up=timezone.localdate() - timedelta(days=1))
        html = self.client.get(reverse("admin:index")).content.decode()
        self.assertIn("follow-up", html)
        self.assertIn(self.url, html)

    def test_sidebar_links_to_the_new_page(self):
        self.assertIn(f'href="{self.url}"', self.client.get(self.url).content.decode())

    def test_roles_office_and_sales_may_edit_pm_may_only_view(self):
        from .. import roles
        self.assertIn(("core", "change_insuranceclaim"), roles.codenames("office"))
        self.assertIn(("core", "add_claimamount"), roles.codenames("sales"))
        self.assertIn(("core", "view_insuranceclaim"), roles.codenames("pm"))
        self.assertNotIn(("core", "change_insuranceclaim"), roles.codenames("pm"))


class InsuranceDetectTests(TestCase):
    def test_strong_words(self):
        for t in ("Roof replacement per claim", "adjuster coming Tuesday", "Insurance job", "customer pays deductible only"):
            self.assertTrue(ins.detect(t)[0], t)
        for t in ("Full reroof 30yr shingles", "reclaimed wood fence", "Repair flashing"):
            self.assertFalse(ins.detect(t)[0], t)

    def test_carrier_and_ambiguous_names(self):
        self.assertEqual(ins.detect("State Farm roof, hail"), (True, "State Farm", ""))
        self.assertFalse(ins.detect("Progressive overhaul of the garage roof")[0])
        self.assertEqual(ins.detect("Progressive claim for hail")[1], "Progressive")

    def test_claim_number(self):
        self.assertEqual(ins.detect("Allstate claim # ab-12345 approved")[2], "AB-12345")
        self.assertEqual(ins.detect("claim number provided later")[2], "")


class InsuranceScanTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)

    def imported(self, text, stage="scheduled", hcp="h1", number="1"):
        j = self.job(stage, hcp_id=hcp)
        Job.objects.filter(pk=j.pk).update(job_number=number)
        Note.objects.create(job=j, body=f"Imported from Housecall Pro job #{number}: {text}.")
        return j

    def test_find_skips_other_jobs_and_existing_claims(self):
        a = self.imported("State Farm claim", hcp="h1", number="1")
        self.imported("Full reroof", hcp="h2", number="2")
        c = self.imported("insurance job", hcp="h3", number="3")
        InsuranceClaim.objects.create(job=c, carrier="X")
        manual = self.job("lead")
        Note.objects.create(job=manual, body="insurance claim started")
        rows = ins.find()["rows"]
        self.assertEqual([r["job"].pk for r in rows], [a.pk])
        self.assertEqual(rows[0]["carrier"], "State Farm")

    def test_apply_makes_claims_and_closes_paid(self):
        a = self.imported("Allstate claim #99887", hcp="h1", number="1")
        b = self.imported("adjuster visit", stage="paid", hcp="h2", number="2")
        self.assertEqual(ins.apply([(a.pk, ""), (b.pk, "  Farmers  ")]), {"made": 2, "skipped": 0})
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual(a.job_type, "insurance")
        self.assertEqual((a.claim.carrier, a.claim.claim_number, a.claim.status), ("Allstate", "99887", "filed"))
        self.assertEqual((b.claim.carrier, b.claim.status), ("Farmers", "closed"))
        self.assertEqual(ins.apply([(a.pk, "x")]), {"made": 0, "skipped": 1})

    def test_unknown_carrier_default(self):
        a = self.imported("insurance job")
        ins.apply([(a.pk, "")])
        self.assertEqual(InsuranceClaim.objects.get(job=a).carrier, "Unknown insurance company")

    def test_page(self):
        a = self.imported("State Farm claim")
        self.assertContains(self.client.get(reverse("insurance_scan")), "State Farm")
        r = self.client.post(reverse("insurance_scan"), {"job": [str(a.pk)], f"carrier_{a.pk}": "State Farm"}, follow=True)
        self.assertContains(r, "marked as insurance")
        self.assertContains(self.client.get(reverse("insurance_scan")), "No imported jobs look like")
        self.assertContains(self.client.post(reverse("insurance_scan"), {}, follow=True), "nothing changed")

    def test_page_permission(self):
        u = get_user_model().objects.create_user("nope", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("insurance_scan")).status_code, 403)

    def test_importer_marks_insurance_jobs(self):
        from .. import hcp_import as hcp
        self.assertEqual(hcp.job_type_for("Allstate claim roof", False), "insurance")
        self.assertEqual(hcp.job_type_for("Allstate claim roof", True), "commercial")
        self.assertEqual(hcp.job_type_for("repair flashing", False), "repair")
