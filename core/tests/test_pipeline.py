"""Tests: pipeline."""
# ruff: noqa
import os
from .common import (
    BoardTestBase,
    Job,
    JobStageHistory,
    MONDAY,
    Note,
    Permission,
    PipelineTestBase,
    ScheduleEntry,
    TestCase,
    at,
    date,
    get_user_model,
    ins,
    json,
    moves,
    pl,
    reverse,
    timedelta,
    timezone,
)


class PipelineBuildTests(PipelineTestBase):
    def test_columns_follow_stage_order_and_hide_closed_by_default(self):
        keys = [c.stage.key for c in pl.build_pipeline().columns]
        self.assertEqual(keys, ["lead", "claim_filed", "estimate", "contracted", "scheduled", "complete", "invoiced"])
        keys = [c.stage.key for c in pl.build_pipeline(show_closed=True).columns]
        self.assertEqual(keys[-2:], ["paid", "lost"])

    def test_cards_totals_and_open_value(self):
        self.job("estimate", contract_total_cents=500000)
        self.job("estimate", name="B", contract_total_cents=250000)
        self.job("paid", name="C", contract_total_cents=900000)
        b = pl.build_pipeline(show_closed=True)
        self.assertEqual((len(self.col(b, "estimate").cards), self.col(b, "estimate").total_cents), (2, 750000))
        self.assertEqual(b.open_value_cents, 750000)  # closed stages don't count as pipeline
        self.assertEqual(b.job_count, 3)

    def test_retail_filter_hides_insurance_only_columns_and_type_filter_applies(self):
        self.job("lead", job_type="retail")
        self.job("claim_filed", name="Ins", job_type="insurance")
        b = pl.build_pipeline(job_type="retail")
        self.assertNotIn("claim_filed", [c.stage.key for c in b.columns])
        self.assertEqual(b.job_count, 1)
        b = pl.build_pipeline(job_type="insurance")
        self.assertIn("claim_filed", [c.stage.key for c in b.columns])
        self.assertEqual(b.job_count, 1)

    def test_rep_and_search_filters(self):
        a = self.job("lead", name="Hayes", address="1 Elm", sales_rep=self.rep)
        b = self.job("lead", name="Rivera", address="2 Cedar")
        shared = os.path.commonprefix([a.job_number, b.job_number])     # "J00..." on a new database; ids keep climbing on PostgreSQL (r369)
        self.assertEqual(pl.build_pipeline(rep=str(self.rep.pk)).job_count, 1)
        self.assertEqual(pl.build_pipeline(rep="none").job_count, 1)
        self.assertEqual(pl.build_pipeline(q="rivera").job_count, 1)
        self.assertEqual(pl.build_pipeline(q="cedar").job_count, 1)
        self.assertEqual(pl.build_pipeline(q=shared).job_count, 2)
        self.assertEqual(pl.build_pipeline(q="zzz").job_count, 0)

    def test_days_in_stage_uses_latest_entry_and_flags_stale(self):
        j = self.job("lead")
        h = JobStageHistory.objects.create(job=j, to_stage=self.s["lead"])
        JobStageHistory.objects.filter(pk=h.pk).update(changed_at=timezone.now() - timedelta(days=20))
        card = self.col(pl.build_pipeline(), "lead").cards[0]
        self.assertEqual((card.days_in_stage, card.stale), (20, True))
        fresh = self.job("lead", name="Fresh")
        cards = self.col(pl.build_pipeline(), "lead").cards
        self.assertEqual([c.job.pk for c in cards], [j.pk, fresh.pk])  # stalest first
        self.assertFalse(cards[1].stale)

    def test_no_history_falls_back_to_created_date(self):
        j = self.job("lead")
        Job.objects.filter(pk=j.pk).update(created_at=timezone.now() - timedelta(days=30))
        self.assertEqual(self.col(pl.build_pipeline(), "lead").cards[0].days_in_stage, 30)

    def test_value_sort(self):
        a = self.job("lead", contract_total_cents=100)
        b = self.job("lead", name="B", contract_total_cents=900)
        ids = [c.job.pk for c in self.col(pl.build_pipeline(sort="value"), "lead").cards]
        self.assertEqual(ids, [b.pk, a.pk])


class PipelineMoveTests(PipelineTestBase):
    def test_move_changes_stage_and_logs_history(self):
        j = self.job("lead")
        r = pl.move_job(j, self.s["estimate"].pk, self.boss)
        j.refresh_from_db()
        self.assertEqual(j.stage, self.s["estimate"])
        h = JobStageHistory.objects.get(job=j)
        self.assertEqual((h.from_stage, h.to_stage, h.changed_by), (self.s["lead"], self.s["estimate"], self.boss))
        self.assertIn("Estimate", r["summary"])

    def test_same_stage_unknown_stage_and_track_mismatch_are_refused(self):
        j = self.job("lead", job_type="retail")
        for stage_id in (self.s["lead"].pk, 99999, self.s["claim_filed"].pk):
            with self.assertRaises(pl.PipelineError):
                pl.move_job(j, stage_id)
        j.refresh_from_db()
        self.assertEqual(j.stage, self.s["lead"])
        self.assertEqual(JobStageHistory.objects.count(), 0)

    def test_insurance_job_can_use_insurance_stage(self):
        j = self.job("lead", job_type="insurance")
        pl.move_job(j, self.s["claim_filed"].pk)

    def test_contracted_sets_sold_date_once_and_warns_without_total(self):
        j = self.job("estimate")
        r = pl.move_job(j, self.s["contracted"].pk)
        j.refresh_from_db()
        self.assertEqual(j.sold_at, timezone.localdate())
        self.assertTrue(any("contract total" in w for w in r["warnings"]))
        old = date(2026, 1, 2)
        j2 = self.job("estimate", name="Y", sold_at=old, contract_total_cents=1000)
        r = pl.move_job(j2, self.s["contracted"].pk)
        j2.refresh_from_db()
        self.assertEqual(j2.sold_at, old)
        self.assertEqual(r["warnings"], [])

    def test_complete_sets_completed_date(self):
        j = self.job("scheduled")
        pl.move_job(j, self.s["complete"].pk)
        j.refresh_from_db()
        self.assertEqual(j.completed_at, timezone.localdate())

    def test_scheduled_without_visits_and_invoiced_without_invoice_warn(self):
        j = self.job("contracted")
        r = pl.move_job(j, self.s["scheduled"].pk)
        self.assertTrue(any("schedule" in w for w in r["warnings"]))
        r = pl.move_job(j, self.s["invoiced"].pk)
        self.assertTrue(any("invoice" in w.lower() for w in r["warnings"]))
        j2 = self.job("contracted", name="Z")
        ScheduleEntry.objects.create(job=j2, kind="install", starts_at=at(MONDAY, 7), ends_at=at(MONDAY, 15))
        self.assertEqual(pl.move_job(j2, self.s["scheduled"].pk)["warnings"], [])

    def test_undo_restores_stage_dates_and_history(self):
        j = self.job("estimate")
        r = pl.move_job(j, self.s["contracted"].pk, self.boss)
        pl.undo_move(r["undo"])
        j.refresh_from_db()
        self.assertEqual((j.stage, j.sold_at), (self.s["estimate"], None))
        self.assertEqual(JobStageHistory.objects.count(), 0)

    def test_undo_refused_if_moved_again(self):
        j = self.job("lead")
        r = pl.move_job(j, self.s["estimate"].pk)
        pl.move_job(j, self.s["contracted"].pk)
        with self.assertRaises(pl.PipelineError):
            pl.undo_move(r["undo"])
        j.refresh_from_db()
        self.assertEqual(j.stage, self.s["contracted"])

    # -- r367: two people moving the same card ---------------------------------------
    def test_a_card_someone_else_just_moved_is_not_moved_again_blind(self):
        j = self.job("lead")
        stale = Job.objects.get(pk=j.pk)                                       # the second person's request loaded it first
        pl.move_job(Job.objects.get(pk=j.pk), self.s["estimate"].pk, self.boss)
        with self.assertRaisesMessage(pl.PipelineError, "was just moved to Estimate by someone else"):
            pl.move_job(stale, self.s["lost"].pk)
        self.assertEqual(Job.objects.get(pk=j.pk).stage, self.s["estimate"])
        self.assertEqual(JobStageHistory.objects.filter(job=j).count(), 1)     # one move, one history row

    def test_moving_writes_the_job_as_it_is_now(self):
        j = self.job("lead")
        Job.objects.filter(pk=j.pk).update(contract_total_cents=555500, heads_up="Dog in yard")   # changed after j was loaded
        pl.move_job(j, self.s["estimate"].pk)
        j = Job.objects.get(pk=j.pk)
        self.assertEqual((j.stage, j.contract_total_cents, j.heads_up), (self.s["estimate"], 555500, "Dog in yard"))

    def test_undo_garbage_payloads(self):
        for bad in ({}, {"job": 1}, {"job": 99999, "from_stage": 1, "to_stage": 2, "sold_at": None, "completed_at": None}):
            with self.assertRaises(pl.PipelineError):
                pl.undo_move(bad)


class PipelineViewTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.j = self.job("lead", name="Hayes", contract_total_cents=1234500)

    def post(self, name, payload, client=None):
        return (client or self.client).post(reverse(name), json.dumps(payload), content_type="application/json")

    def test_page_renders_cards_and_money(self):
        r = self.client.get(reverse("pipeline_board"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Hayes")
        self.assertContains(r, "$12,345")

    def test_page_handles_garbage_filters(self):
        r = self.client.get(reverse("pipeline_board") + "?type=zzz&rep=abc&sort=bad&q=" + "x" * 500)
        self.assertEqual(r.status_code, 200)

    def test_move_and_undo_over_http_with_log_entry(self):
        from django.contrib.admin.models import LogEntry
        d = self.post("pipeline_move", {"job": self.j.pk, "stage": self.s["estimate"].pk}).json()
        self.assertTrue(d["ok"])
        self.j.refresh_from_db()
        self.assertEqual(self.j.stage, self.s["estimate"])
        self.assertTrue(LogEntry.objects.filter(object_id=str(self.j.pk), change_message__contains="Pipeline board").exists())
        self.assertTrue(self.post("pipeline_undo", d["undo"]).json()["ok"])
        self.j.refresh_from_db()
        self.assertEqual(self.j.stage, self.s["lead"])

    def test_board_refuses_a_move_from_a_stage_the_card_has_already_left(self):
        Job.objects.filter(pk=self.j.pk).update(stage=self.s["estimate"])      # someone else moved it; this board still shows it in Lead
        r = self.post("pipeline_move", {"job": self.j.pk, "stage": self.s["contracted"].pk, "from": self.s["lead"].pk})
        self.assertEqual(r.status_code, 400)
        self.assertIn("by someone else", r.json()["error"])
        self.assertEqual(Job.objects.get(pk=self.j.pk).stage, self.s["estimate"])
        ok = self.post("pipeline_move", {"job": self.j.pk, "stage": self.s["contracted"].pk, "from": self.s["estimate"].pk})
        self.assertTrue(ok.json()["ok"])
        self.assertContains(self.client.get(reverse("pipeline_board")), "closest('.pb-col')")   # the board sends where it saw the card

    def test_bad_requests_and_permissions(self):
        for payload in ({}, {"job": self.j.pk}, {"job": self.j.pk, "stage": "x"}, {"job": self.j.pk, "stage": True},
                        {"job": 9999, "stage": self.s["estimate"].pk}, {"job": self.j.pk, "stage": self.s["claim_filed"].pk}):
            self.assertEqual(self.post("pipeline_move", payload).status_code, 400, payload)
        self.assertEqual(self.client.get(reverse("pipeline_move")).status_code, 405)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_job"]))
        c = self.client_class(); c.force_login(viewer)
        self.assertEqual(self.post("pipeline_move", {"job": self.j.pk, "stage": self.s["estimate"].pk}, c).status_code, 403)
        self.assertEqual(self.post("pipeline_undo", {}, c).status_code, 403)


class WholeDollarsTests(TestCase):
    def test_formats_and_rounds_cents(self):
        self.assertEqual(pl.whole_dollars(0), "0")
        self.assertEqual(pl.whole_dollars(1234500), "12,345")
        self.assertEqual(pl.whole_dollars(1234549), "12,345")
        self.assertEqual(pl.whole_dollars(1234550), "12,346")
        self.assertEqual(pl.whole_dollars(-250000), "-2,500")


class EntryDetailTests(BoardTestBase):
    def setUp(self):
        self.boss = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")
        self.client.force_login(self.boss)
        self.job.primary_contact.phone = "501-555-0100"
        self.job.primary_contact.save()
        self.entry = self.visit(MONDAY, assigned_crew=self.crew, notes="Bring ladder")

    def get(self, pk=None, client=None):
        return (client or self.client).get(reverse("schedule_entry_detail", args=[pk or self.entry.pk]))

    def test_returns_what_the_panel_shows(self):
        d = self.get().json()
        self.assertTrue(d["ok"])
        self.assertEqual((d["kind"], d["status"], d["client"], d["phone"], d["crew"], d["notes"]),
                         ("Install", "Planned", "Pat Customer", "501-555-0100", "Crew A", "Bring ladder"))
        self.assertEqual(d["crew_members"], ["Lee Lead", "Al Laborer", "Bo Laborer"])
        self.assertIn("12 Oak St", d["address"])
        self.assertIn("Monday, October 5", d["when"])
        self.assertIn("7:00 AM - 3:00 PM", d["when"])
        self.assertTrue(d["rainable"] and d["can_edit"])
        self.assertTrue(d["edit_url"].startswith("/app/core/scheduleentry/"))

    def test_unassigned_delivery_and_multi_day_labels(self):
        dv = self.visit(MONDAY, kind="delivery")
        d = self.get(dv.pk).json()
        self.assertEqual((d["crew"], d["people"], d["rainable"]), ("", [], False))
        multi = self.visit(MONDAY, days=2)
        self.assertIn(" to Wednesday", self.get(multi.pk).json()["when"])

    def test_missing_and_permissions(self):
        self.assertEqual(self.get(99999).status_code, 404)
        nobody = get_user_model().objects.create_user("n", "n@example.com", "pw", is_staff=True)
        c = self.client_class(); c.force_login(nobody)
        self.assertEqual(self.get(client=c).status_code, 403)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_scheduleentry"]))
        c2 = self.client_class(); c2.force_login(viewer)
        d = self.get(client=c2).json()
        self.assertEqual((d["ok"], d["can_edit"], d["rainable"]), (True, False, False))


class PipelineDetailTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.j = self.job("estimate", name="Hayes", job_type="retail", contract_total_cents=1234500, sales_rep=self.rep)
        Note.objects.create(job=self.j, body="Call after 4pm")
        JobStageHistory.objects.create(job=self.j, from_stage=self.s["lead"], to_stage=self.s["estimate"])

    def get(self, pk=None, client=None):
        return (client or self.client).get(reverse("pipeline_job_detail", args=[pk or self.j.pk]))

    def test_panel_data(self):
        d = self.get().json()
        self.assertTrue(d["ok"])
        self.assertEqual((d["client"], d["stage"], d["value"], d["rep"], d["notes"]), ("Hayes", "Estimate", "12,345", "Sam Sales", ["Call after 4pm"]))
        self.assertEqual(d["history"][0]["to"], "Estimate")
        labels = [s["label"] for s in d["stages"]]
        self.assertIn("Contracted", labels)
        self.assertNotIn("Claim filed", labels)  # insurance-only stage is not offered for a retail job
        self.assertIsNone(d["claim"])
        self.assertTrue(d["can_edit"])

    def test_insurance_job_offers_insurance_stages(self):
        ins = self.job("lead", name="Ins", job_type="insurance")
        self.assertIn("Claim filed", [s["label"] for s in self.get(ins.pk).json()["stages"]])

    def test_upcoming_visits_listed_and_cancelled_hidden(self):
        future = timezone.now() + timedelta(days=2)
        ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=future, ends_at=future + timedelta(hours=8))
        ScheduleEntry.objects.create(job=self.j, kind="tearoff", starts_at=future, ends_at=future + timedelta(hours=8), status="cancelled")
        v = self.get().json()["visits"]
        self.assertEqual(len(v), 1)
        self.assertTrue(v[0].startswith("Install:"))

    def test_missing_and_permissions(self):
        self.assertEqual(self.get(99999).status_code, 404)
        nobody = get_user_model().objects.create_user("n", "n@example.com", "pw", is_staff=True)
        c = self.client_class(); c.force_login(nobody)
        self.assertEqual(self.get(client=c).status_code, 403)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_job"]))
        c2 = self.client_class(); c2.force_login(viewer)
        self.assertEqual(self.get(client=c2).json()["can_edit"], False)


class StatusChangeTests(BoardTestBase):
    def setUp(self):
        self.boss = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")
        self.client.force_login(self.boss)

    def post(self, payload, client=None):
        return (client or self.client).post(reverse("schedule_status"), json.dumps(payload), content_type="application/json")

    def test_allowed_transitions_and_summary(self):
        v = self.visit(MONDAY, assigned_crew=self.crew)
        for new, word in (("confirmed", "Confirmed"), ("in_progress", "Started"), ("done", "Marked done")):
            r = moves.set_status(ScheduleEntry.objects.get(pk=v.pk), new)
            self.assertTrue(r["summary"].startswith(word), r["summary"])
            self.assertEqual(ScheduleEntry.objects.get(pk=v.pk).status, new)

    def test_disallowed_transitions_are_refused(self):
        v = self.visit(MONDAY)
        for bad in ("rained_out", "bogus", "planned"):
            with self.assertRaises(moves.MoveError):
                moves.set_status(v, bad)
        done = self.visit(MONDAY, status="done")
        with self.assertRaises(moves.MoveError):
            moves.set_status(done, "cancelled")
        v.refresh_from_db()
        self.assertEqual(v.status, "planned")

    def test_cancel_restore_and_undo(self):
        v = self.visit(MONDAY, assigned_crew=self.crew)
        r = moves.set_status(v, "cancelled")
        self.assertEqual(ScheduleEntry.objects.get(pk=v.pk).status, "cancelled")
        moves.restore(r["undo"])
        self.assertEqual(ScheduleEntry.objects.get(pk=v.pk).status, "planned")
        moves.set_status(ScheduleEntry.objects.get(pk=v.pk), "cancelled")
        moves.set_status(ScheduleEntry.objects.get(pk=v.pk), "planned")  # Restore
        self.assertEqual(ScheduleEntry.objects.get(pk=v.pk).status, "planned")

    def test_rained_out_can_only_be_cancelled(self):
        v = self.visit(MONDAY, status="rained_out")
        self.assertEqual([a["status"] for a in moves.status_actions(v)], ["cancelled"])

    def test_warnings(self):
        a = self.visit(MONDAY, assigned_crew=self.crew, status="cancelled")
        self.visit(MONDAY, assigned_crew=self.crew)
        r = moves.set_status(a, "planned")
        self.assertTrue(any("Double-booked" in w for w in r["warnings"]))
        nobody = self.visit(MONDAY + timedelta(days=1))
        self.assertTrue(any("Nobody is assigned" in w for w in moves.set_status(nobody, "confirmed")["warnings"]))
        delivery = self.visit(MONDAY + timedelta(days=1), kind="delivery")
        self.assertEqual(moves.set_status(delivery, "confirmed")["warnings"], [])
        future = self.visit(timezone.localdate() + timedelta(days=5), assigned_crew=self.crew)
        self.assertTrue(any("future" in w for w in moves.set_status(future, "done")["warnings"]))

    def test_endpoint_roundtrip_history_and_errors(self):
        from django.contrib.admin.models import LogEntry
        v = self.visit(MONDAY, assigned_crew=self.crew)
        d = self.post({"entry": v.pk, "status": "confirmed"}).json()
        self.assertTrue(d["ok"])
        self.assertTrue(LogEntry.objects.filter(object_id=str(v.pk), change_message__contains="Confirmed").exists())
        self.assertTrue(self.client.post(reverse("schedule_undo"), json.dumps(d["undo"]), content_type="application/json").json()["ok"])
        v.refresh_from_db()
        self.assertEqual(v.status, "planned")
        for payload in ({}, {"entry": v.pk}, {"entry": v.pk, "status": 5}, {"entry": 9999, "status": "done"}, {"entry": v.pk, "status": "rained_out"}):
            self.assertEqual(self.post(payload).status_code, 400, payload)
        self.assertEqual(self.client.get(reverse("schedule_status")).status_code, 405)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_scheduleentry"]))
        c = self.client_class(); c.force_login(viewer)
        self.assertEqual(self.post({"entry": v.pk, "status": "done"}, c).status_code, 403)

    def test_detail_lists_actions_only_for_editors(self):
        v = self.visit(MONDAY)
        d = self.client.get(reverse("schedule_entry_detail", args=[v.pk])).json()
        self.assertEqual([a["status"] for a in d["actions"]], ["confirmed", "in_progress", "done", "cancelled"])
        self.assertTrue(d["actions"][-1]["danger"])
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_scheduleentry"]))
        c = self.client_class(); c.force_login(viewer)
        self.assertEqual(c.get(reverse("schedule_entry_detail", args=[v.pk])).json()["actions"], [])


class EmptyColumnTests(PipelineTestBase):
    def test_empty_stages_are_marked_compact_and_filled_ones_are_not(self):
        self.job("estimate")
        self.client.force_login(self.boss)
        html = self.client.get(reverse("pipeline_board")).content.decode()
        import re
        tag = lambda sid: re.search(r'<section class="([^"]*)" data-stage="%d"' % sid, html).group(1)
        self.assertIn("is-empty", tag(self.s["lead"].pk))
        self.assertNotIn("is-empty", tag(self.s["estimate"].pk))
        self.assertIn("pb-col:not(.is-empty)", html)  # scrolls to the first stage with jobs


class FoldableColumnTests(PipelineTestBase):
    def test_stage_headings_are_tap_targets_that_fold(self):
        self.job("estimate")
        self.client.force_login(self.boss)
        html = self.client.get(reverse("pipeline_board")).content.decode()
        self.assertEqual(html.count('class="pb-head" role="button"'), len(pl.build_pipeline().columns))
        self.assertIn("topside-pipeline-folded", html)
