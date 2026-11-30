"""Tests: visits."""
# ruff: noqa
from .common import (
    Decimal,
    Employee,
    MyDayBase,
    Permission,
    ScheduleEntry,
    Subcontractor,
    VisitListBase,
    _json,
    get_user_model,
    moves,
    myday,
    reverse,
    roles,
    timedelta,
    timezone,
)


class VisitListTests(VisitListBase):
    """Visit list: customers -> jobs -> visits."""

    def test_visits_group_under_job_under_customer(self):
        self.visit(self.hayes, "tearoff", 1, crew=self.crew_a)
        self.visit(self.hayes, "install", 2, crew=self.crew_a)
        self.visit(self.hayes2, "inspection", 3, crew=self.crew_b)
        self.visit(self.lee, "install", 4, crew=self.crew_b)
        v = self.build()
        self.assertEqual((v.total_customers, v.total_visits), (2, 4))
        hayes = next(c for c in v.customers if c.name == "Pat Hayes")
        self.assertEqual((hayes.visit_count, len(hayes.jobs)), (3, 2))
        j1 = next(j for j in hayes.jobs if j.id == self.hayes.pk)
        self.assertEqual([i.kind for i in j1.visits], ["Tear-off", "Install"])        # oldest first inside a job

    def test_default_hides_done_cancelled_and_past(self):
        self.visit(self.hayes, "tearoff", 1, crew=self.crew_a, status="done")
        self.visit(self.hayes, "install", 2, crew=self.crew_a, status="cancelled")
        self.visit(self.hayes, "cleanup", -3, crew=self.crew_a)
        keep = self.visit(self.hayes, "walkthrough", 5, crew=self.crew_a, status="confirmed")
        v = self.build()
        self.assertEqual([i.id for c in v.customers for j in c.jobs for i in j.visits], [keep.pk])

    def test_when_and_status_filters(self):
        past = self.visit(self.hayes, "cleanup", -3, crew=self.crew_a)
        done = self.visit(self.hayes, "tearoff", 1, crew=self.crew_a, status="done")
        rained = self.visit(self.hayes, "install", 2, crew=self.crew_a, status="rained_out")
        ids = lambda **kw: sorted(i.id for c in self.build(**kw).customers for j in c.jobs for i in j.visits)
        self.assertEqual(ids(when="past", status="all"), [past.pk])
        self.assertEqual(ids(when="all", status="all"), sorted([past.pk, done.pk, rained.pk]))
        self.assertEqual(ids(when="upcoming", status="done"), [done.pk])
        self.assertEqual(ids(when="upcoming", status="rained_out"), [rained.pk])
        self.assertEqual(ids(when="nonsense", status="nonsense"), ids())      # bad values fall back to defaults

    def test_kind_filter(self):
        self.visit(self.hayes, "tearoff", 1, crew=self.crew_a)
        self.visit(self.lee, "install", 2, crew=self.crew_a)
        self.assertEqual(self.names(kind="install"), ["Dana Lee"])
        self.assertEqual(len(self.names(kind="bogus")), 2)

    def test_unassigned_flag_and_filter(self):
        self.visit(self.hayes, "install", 1)                                   # nobody on it
        self.visit(self.hayes, "delivery", 1)                                  # deliveries never need a crew
        self.visit(self.lee, "install", 2, crew=self.crew_a)
        emp = Employee.objects.create(name="Solo Sam", role="laborer")
        e = self.visit(self.hayes2, "cleanup", 3)
        e.employees.add(emp)                                                    # an individual counts as assigned
        v = self.build()
        hayes = next(c for c in v.customers if c.name == "Pat Hayes")
        self.assertEqual((v.unassigned_total, hayes.unassigned_count), (1, 1))
        self.assertEqual(self.names(needs_assignment=True), ["Pat Hayes"])
        only = self.build(needs_assignment=True)
        self.assertEqual(only.total_visits, 1)

    def test_sub_and_people_show_in_who(self):
        sub = Subcontractor.objects.create(company="Ace Roofing")
        self.visit(self.lee, "install", 1, assigned_subcontractor=sub)
        emp = Employee.objects.create(name="Pat Nolan", role="crew_lead")
        e = self.visit(self.hayes, "cleanup", 2, crew=self.crew_a)
        e.employees.add(emp)
        v = self.build()
        who = {i.kind: i.who for c in v.customers for j in c.jobs for i in j.visits}
        self.assertEqual(who["Install"], "Ace Roofing (sub)")
        self.assertEqual(who["Cleanup"], "Crew A + Pat Nolan")

    def test_search_narrows_visits_not_just_customers(self):
        self.visit(self.hayes, "tearoff", 1, crew=self.crew_a)
        self.visit(self.hayes, "install", 2, crew=self.crew_b)
        self.visit(self.lee, "install", 3, crew=self.crew_a)
        got = lambda q: sorted((c.name, i.kind) for c in self.build(q=q).customers for j in c.jobs for i in j.visits)
        self.assertEqual(got("hayes install"), [("Pat Hayes", "Install")])
        self.assertEqual(got("crew b"), [("Pat Hayes", "Install")])
        self.assertEqual(got("crew a tear"), [("Pat Hayes", "Tear-off")])
        self.assertEqual(got("oak"), sorted([("Pat Hayes", "Tear-off"), ("Pat Hayes", "Install"), ("Dana Lee", "Install")]))
        self.assertEqual(got("elm"), [])
        self.assertEqual(got("5015550142"), sorted([("Pat Hayes", "Tear-off"), ("Pat Hayes", "Install")]))
        self.assertEqual(got(self.lee.job_number.lower()), [("Dana Lee", "Install")])

    def test_search_unassigned_word_finds_open_visits(self):
        self.visit(self.hayes, "install", 1)
        self.visit(self.lee, "install", 2, crew=self.crew_a)
        self.assertEqual(self.names(q="unassigned"), ["Pat Hayes"])

    def test_sorting(self):
        self.visit(self.lee, "install", 1, crew=self.crew_a)
        self.visit(self.hayes, "install", 5, crew=self.crew_a)
        self.assertEqual(self.names(), ["Dana Lee", "Pat Hayes"])                       # soonest first
        self.assertEqual(self.names(sort="name"), ["Dana Lee", "Pat Hayes"])
        ScheduleEntry.objects.filter(job=self.hayes).update(created_at=timezone.now() + timedelta(hours=1))
        self.assertEqual(self.names(sort="added"), ["Pat Hayes", "Dana Lee"])
        self.visit(self.lee, "cleanup", -9, crew=self.crew_a)
        self.visit(self.hayes, "cleanup", -2, crew=self.crew_a)
        self.assertEqual(self.names(when="past"), ["Pat Hayes", "Dana Lee"])            # looking back: most recent first

    def test_multi_day_visit_text_and_paging(self):
        self.visit(self.lee, "install", 1, hours=30, crew=self.crew_a)
        t = self.build().customers[0].jobs[0].visits[0].when
        self.assertIn(" to ", t)
        for i in range(5):
            self.visit(self.job("lead", name=f"Zed {i}", address=f"{i} Birch"), "inspection", 10 + i, crew=self.crew_a)
        d = self.build(per_page=2)
        self.assertEqual((d.total_customers, d.pages, len(d.customers)), (6, 3, 2))
        self.assertEqual(self.build(per_page=2, page=99).page, 3)

    def test_few_customers_open_automatically(self):
        self.visit(self.lee, "install", 1, crew=self.crew_a)
        self.assertTrue(self.build().customers[0].expanded)
        for i in range(12):
            self.visit(self.job("lead", name=f"Zed {i}", address=f"{i} Birch"), "inspection", 10 + i, crew=self.crew_a)
        self.assertFalse(any(c.expanded for c in self.build().customers))

    def test_view_renders_and_is_permissioned(self):
        self.visit(self.hayes, "install", 1)
        r = self.client.get(reverse("visit_list"), {"q": "hayes", "page": "x", "when": "zzz"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Nobody assigned")
        self.assertContains(r, 'id="cd-live"')
        self.assertContains(r, reverse("admin:core_scheduleentry_changelist"))          # table view stays one click away
        nobody = get_user_model().objects.create_user("n", "n@example.com", "pw", is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.client.get(reverse("visit_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("schedule_board")).status_code, 403)       # the boards list every customer and visit
        self.assertEqual(self.client.get(reverse("pipeline_board")).status_code, 403)

    def test_view_hides_edit_links_without_change_permission(self):
        from django.contrib.auth.models import Permission
        self.visit(self.hayes, "install", 1, crew=self.crew_a)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_scheduleentry"))
        self.client.force_login(viewer)
        r = self.client.get(reverse("visit_list"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, ">Edit<")
        self.assertContains(r, ">Schedule<")

    def test_sidebar_visit_list_points_at_the_new_page(self):
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, 'href="' + reverse("visit_list") + '"')

    def test_html_in_notes_and_names_is_escaped(self):
        self.visit(self.lee, "install", 1, crew=self.crew_a, notes="<b>gate</b>")
        r = self.client.get(reverse("visit_list"))
        self.assertNotContains(r, "<b>gate</b>")
        self.assertContains(r, "&lt;b&gt;gate&lt;/b&gt;")


class VisitListStatusButtonTests(VisitListBase):
    """Quick status buttons on visit lines (reuse the schedule board's status rules and endpoint)."""

    def test_each_visit_carries_the_actions_its_status_allows(self):
        self.visit(self.hayes, "install", 1, crew=self.crew_a)
        self.visit(self.hayes, "tearoff", 2, crew=self.crew_a, status="confirmed")
        self.visit(self.lee, "install", 3, crew=self.crew_a, status="in_progress")
        got = {i.status_key: [a["status"] for a in i.actions] for c in self.build().customers for j in c.jobs for i in j.visits}
        self.assertEqual(got["planned"], ["confirmed", "in_progress", "done", "cancelled"])
        self.assertEqual(got["confirmed"], ["in_progress", "done", "planned", "cancelled"])
        self.assertEqual(got["in_progress"], ["done", "confirmed", "cancelled"])
        self.visit(self.lee, "cleanup", 4, crew=self.crew_a, status="done")
        self.visit(self.lee, "punch_list", 5, crew=self.crew_a, status="rained_out")
        self.visit(self.lee, "walkthrough", 6, crew=self.crew_a, status="cancelled")
        every = {i.status_key: [(a["status"], a["label"]) for a in i.actions] for c in self.build(status="all").customers for j in c.jobs for i in j.visits}
        self.assertEqual(every["done"], [("in_progress", "Reopen")])
        self.assertEqual(every["cancelled"], [("planned", "Restore")])
        self.assertEqual(every["rained_out"], [("cancelled", "Cancel visit")])      # rained out only via the rain-out flow

    def test_buttons_render_for_editors_only(self):
        from django.contrib.auth.models import Permission
        e = self.visit(self.hayes, "install", 1, crew=self.crew_a)
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, f'data-visit="{e.pk}"')
        self.assertContains(r, 'data-status="confirmed"')
        self.assertContains(r, 'data-danger="1"')
        self.assertContains(r, reverse("schedule_status"))
        # Arming the cancel and rain-out double-tap confirms announces through the toast
        self.assertContains(r, "Click the button again within 5 seconds to cancel this visit.")
        self.assertContains(r, "Click the button again within 6 seconds to confirm the rain-out.")
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_scheduleentry"))
        self.client.force_login(viewer)
        r = self.client.get(reverse("visit_list"))
        self.assertNotContains(r, "data-visit=")
        self.assertNotContains(r, "vl-act\"")

    def test_status_endpoint_round_trip_from_the_list(self):
        import json as _json
        e = self.visit(self.hayes, "install", 1)          # nobody assigned
        r = self.client.post(reverse("schedule_status"), _json.dumps({"entry": e.pk, "status": "confirmed"}), content_type="application/json").json()
        self.assertTrue(r["ok"])
        self.assertIn("Nobody is assigned to this visit yet.", r["warnings"])
        e.refresh_from_db()
        self.assertEqual(e.status, "confirmed")
        r2 = self.client.post(reverse("schedule_undo"), _json.dumps(r["undo"]), content_type="application/json").json()
        self.assertTrue(r2["ok"])
        e.refresh_from_db()
        self.assertEqual(e.status, "planned")

    def test_page_works_without_the_logging_settings(self):
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, 'id="bk-log"')


class VisitListRainButtonTests(VisitListBase):
    """Rain out from the visit list (same endpoint and rules as the schedule board)."""

    def items(self, **kw):
        return {i.id: i for c in self.build(**kw).customers for j in c.jobs for i in j.visits}

    def post(self, name, payload):
        import json as _json
        return self.client.post(reverse(name), _json.dumps(payload), content_type="application/json").json()

    def test_only_weather_sensitive_live_visits_get_a_rain_day(self):
        inst = self.visit(self.hayes, "install", 1, crew=self.crew_a)
        deliv = self.visit(self.hayes, "delivery", 2)
        clean = self.visit(self.hayes, "walkthrough", 3, crew=self.crew_a)
        done = self.visit(self.lee, "tearoff", 4, crew=self.crew_a, status="done")
        rain = self.visit(self.lee, "install", 5, crew=self.crew_a, status="rained_out")
        got = self.items(status="all")
        self.assertTrue(got[inst.pk].rain_day)
        for e in (deliv, clean, done, rain):
            self.assertEqual(got[e.pk].rain_day, "", e.kind)

    def test_rain_day_is_start_day_for_future_and_today_for_a_multiday_visit_under_way(self):
        future = self.visit(self.hayes, "install", 3, crew=self.crew_a)
        got = self.items()[future.pk]
        self.assertEqual(got.rain_day, timezone.localtime(future.starts_at).date().isoformat())
        today = timezone.localtime().replace(hour=7, minute=0, second=0, microsecond=0)
        multi = ScheduleEntry.objects.create(job=self.lee, kind="install", starts_at=today - timedelta(days=1), ends_at=today + timedelta(days=2, hours=9), assigned_crew=self.crew_a, status="in_progress")
        self.assertEqual(self.items()[multi.pk].rain_day, timezone.localdate().isoformat())

    def test_button_renders_for_people_who_may_rain_out_only(self):
        from django.contrib.auth.models import Permission
        e = self.visit(self.hayes, "install", 1, crew=self.crew_a)
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, "data-rain-day=")
        self.assertContains(r, reverse("schedule_rain"))
        editor = get_user_model().objects.create_user("ed", "e@example.com", "pw", is_staff=True)
        editor.user_permissions.add(*Permission.objects.filter(codename__in=["view_scheduleentry", "change_scheduleentry"]))
        self.client.force_login(editor)                       # may change but not add: the rain endpoint refuses, so no button
        r = self.client.get(reverse("visit_list"))
        self.assertContains(r, 'data-status="confirmed"')
        self.assertNotContains(r, "data-rain-day=")

    def test_dry_run_then_rain_out_then_undo(self):
        e = self.visit(self.hayes, "install", 2, crew=self.crew_a)
        day = self.items()[e.pk].rain_day
        dry = self.post("schedule_rain", {"day": day, "entries": [e.pk], "dry_run": True})
        self.assertTrue(dry["ok"])
        self.assertEqual([v["split"] for v in dry["visits"]], [False])
        e.refresh_from_db()
        self.assertEqual(e.status, "planned")                 # a dry run changes nothing
        res = self.post("schedule_rain", {"day": day, "entries": [e.pk]})
        self.assertTrue(res["ok"])
        e.refresh_from_db()
        self.assertEqual(e.status, "rained_out")
        self.assertNotIn(e.pk, self.items())                  # drops off the default (active) list
        self.assertIn(e.pk, self.items(status="rained_out"))
        self.assertTrue(self.post("schedule_undo", res["undo"])["ok"])
        e.refresh_from_db()
        self.assertEqual(e.status, "planned")

    def test_multiday_visit_only_rains_out_the_chosen_day(self):
        s = self.n.replace(hour=7) + timedelta(days=2)
        e = ScheduleEntry.objects.create(job=self.hayes, kind="install", starts_at=s, ends_at=s + timedelta(days=2, hours=9), assigned_crew=self.crew_a)
        day = self.items()[e.pk].rain_day
        dry = self.post("schedule_rain", {"day": day, "entries": [e.pk], "dry_run": True})
        self.assertTrue(dry["visits"][0]["split"])            # the button says "only <day>"
        self.assertEqual(ScheduleEntry.objects.filter(job=self.hayes, status="rained_out").count(), 0)
        self.post("schedule_rain", {"day": day, "entries": [e.pk]})
        self.assertEqual(ScheduleEntry.objects.filter(job=self.hayes, status="rained_out").count(), 1)
        self.assertGreaterEqual(ScheduleEntry.objects.filter(job=self.hayes).exclude(status="rained_out").count(), 1)


class WorkItemTests(MyDayBase):
    def setUp(self):
        super().setUp()
        self.boss = get_user_model().objects.create_superuser("wiboss", password="pw")
        self.v1 = self.visit(days=0, kind="tearoff")
        self.v2 = self.visit(days=1, kind="install")
        from ..models import VisitLine
        VisitLine.objects.create(visit=self.v1, description="Tear off north slope", quantity=Decimal("14.00"), unit="squares", done=True)
        VisitLine.objects.create(visit=self.v1, description="Haul debris", sort_order=1)
        VisitLine.objects.create(visit=self.v2, description="Install shingles", quantity=Decimal("24"), unit="squares")

    def test_text_shows_quantity_and_unit_only_when_given(self):
        from ..models import VisitLine
        self.assertEqual(VisitLine.objects.get(description="Tear off north slope").text, "Tear off north slope (14 squares)")
        self.assertEqual(VisitLine.objects.get(description="Haul debris").text, "Haul debris")

    def test_visit_page_has_the_work_item_rows(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("admin:core_scheduleentry_change", args=[self.v1.pk]))
        self.assertContains(r, "Work items")
        self.assertContains(r, "Tear off north slope")

    def test_days_section_lists_each_days_work_with_ticks(self):
        from .. import job_days
        info = job_days.build(self.job1)
        self.assertEqual([i["text"] for i in info["days"][0]["items"]], ["Tear off north slope (14 squares)", "Haul debris"])
        self.assertTrue(info["days"][0]["items"][0]["done"])
        self.assertEqual([i["text"] for i in info["days"][1]["items"]], ["Install shingles (24 squares)"])

    def test_my_day_shows_work_for_the_visit(self):
        self.client.force_login(self.al_user)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, "Work for this visit")
        self.assertContains(r, "Tear off north slope (14 squares)")

    def test_job_overview_lists_work_under_upcoming_visits(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse("job_overview", args=[self.job1.pk]))
        self.assertContains(r, "Install shingles (24 squares)")

    def test_rain_out_reschedule_carries_only_unfinished_work(self):
        from .. import moves
        from ..models import VisitLine
        self.v1.status = "rained_out"
        self.v1.save()
        self.client.force_login(self.boss)
        moves.apply_move(self.v1, delta_days=3)               # the same move the schedule board makes
        new = moves.ScheduleEntry.objects.get(rescheduled_from=self.v1)
        self.assertEqual(list(VisitLine.objects.filter(visit=new).values_list("description", flat=True)), ["Haul debris"])

    def test_roles_follow_the_schedule(self):
        from .. import roles
        for role in ("owner", "office", "dispatcher", "pm"):
            self.assertIn(("core", "change_visitline"), roles.codenames(role), role)
        self.assertIn(("core", "view_visitline"), roles.codenames("sales"))
        self.assertNotIn(("core", "change_visitline"), roles.codenames("sales"))
        self.assertFalse(any(c.endswith("visitline") for _, c in roles.codenames("laborer")))

    def test_demo_seed_adds_work_once(self):
        from ..demo import seed as demo_seed
        from ..models import VisitLine
        VisitLine.objects.all().delete()
        n = demo_seed.add_work_items()
        self.assertGreater(n, 0)
        self.assertEqual(demo_seed.add_work_items(), 0)


class WorkItemTickTests(MyDayBase):
    def setUp(self):
        super().setUp()
        from ..models import VisitLine
        self.boss = get_user_model().objects.create_superuser("wiboss2", password="pw")
        self.v1 = self.visit(days=0, kind="tearoff")
        VisitLine.objects.create(visit=self.v1, description="Haul debris", sort_order=1)

    def _item(self, desc="Haul debris"):
        from ..models import VisitLine
        return VisitLine.objects.get(description=desc)

    def test_crew_member_on_the_visit_can_tick_and_untick(self):
        item = self._item()
        self.client.force_login(self.al_user)
        r = self.post("visit_item", {"item": item.pk, "done": True})
        self.assertEqual(r.status_code, 200)
        item.refresh_from_db()
        self.assertTrue(item.done)
        r = self.post("visit_item", {"item": item.pk, "done": False})
        item.refresh_from_db()
        self.assertFalse(item.done)

    def test_tick_is_logged_on_the_visit(self):
        from django.contrib.admin.models import LogEntry
        self.client.force_login(self.al_user)
        self.post("visit_item", {"item": self._item().pk, "done": True})
        self.assertTrue(LogEntry.objects.filter(object_id=str(self.v1.pk), change_message__contains="Haul debris").exists())

    def test_crew_not_on_the_visit_is_refused(self):
        User = get_user_model()
        u = User.objects.create_user("cyu", password="pw", is_staff=True)
        self.cy.user = u
        self.cy.save()
        self.client.force_login(u)
        r = self.post("visit_item", {"item": self._item().pk, "done": True})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(self._item().done)

    def test_manager_can_tick_and_bad_input_is_rejected(self):
        self.client.force_login(self.boss)
        self.assertEqual(self.post("visit_item", {"item": self._item().pk, "done": True}).status_code, 200)
        self.assertEqual(self.post("visit_item", {"item": self._item().pk, "done": "yes"}).status_code, 400)
        self.assertEqual(self.post("visit_item", {"item": 999999, "done": True}).status_code, 400)
        self.assertEqual(self.client.get(reverse("visit_item")).status_code, 405)

    def test_my_day_has_tick_buttons(self):
        self.client.force_login(self.al_user)
        r = self.client.get(reverse("myday"))
        self.assertContains(r, 'data-item="%d"' % self._item().pk)
        self.assertContains(r, "data-item-url")

    def test_detail_json_lists_items_and_can_tick(self):
        self.client.force_login(self.boss)
        d = self.client.get(reverse("schedule_entry_detail", args=[self.v1.pk])).json()
        self.assertEqual(d["items"][0]["text"], "Haul debris")
        self.assertTrue(d["can_tick"])


class CrewLeadSeesTheirCrewTests(MyDayBase):
    def setUp(self):
        super().setUp()
        User = get_user_model()
        self.lead_user = User.objects.create_user("lee", password="pw", is_staff=True)
        self.lead.user = self.lead_user
        self.lead.save()
        self.visit(kind="tearoff")                                           # Crew A: Lee leads, Al and Bo are members
        self.visit(job=self.job2, kind="install", crew=None, named=[self.cy])  # Cy is on Crew B, not Lee's crew
        self.client.force_login(self.lead_user)

    def test_scope_is_the_crew_the_person_leads_and_managers_see_all(self):
        self.assertEqual(myday.peek_scope(self.lead_user), {self.al.pk, self.bo.pk})
        self.assertIsNone(myday.peek_scope(self.boss))
        self.assertEqual(myday.peek_scope(self.al_user), set())               # a plain crew member sees nobody else

    def test_inactive_crew_does_not_count(self):
        self.crew.active = False
        self.crew.save()
        self.assertEqual(myday.peek_scope(self.lead_user), set())

    def test_crew_days_page_lists_only_their_crew_and_is_called_my_crew(self):
        r = self.client.get(reverse("crew_days"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "My crew")
        self.assertContains(r, "Al Laborer")
        self.assertContains(r, "Bo Laborer")
        self.assertNotContains(r, "Cy Other")
        self.assertContains(self.client.get(reverse("myday")), reverse("crew_days"))   # sidebar entry

    def test_lead_can_open_a_members_day_read_only_but_not_someone_elses(self):
        r = self.client.get(reverse("myday"), {"as": self.al.pk})
        self.assertContains(r, "Al Laborer&rsquo;s day")
        self.assertContains(r, "read-only")
        r = self.client.get(reverse("myday"), {"as": self.cy.pk})
        self.assertNotContains(r, "Cy Other&rsquo;s day")
        r = self.client.get(reverse("field_mode"), {"as": self.cy.pk})
        self.assertNotContains(r, "Viewing Cy Other")
        self.assertContains(self.client.get(reverse("field_mode"), {"as": self.bo.pk}), "Viewing Bo Laborer")

    def test_the_dropdown_only_offers_their_crew(self):
        r = self.client.get(reverse("myday"))
        self.assertContains(r, "Al Laborer")
        self.assertNotContains(r, "Cy Other")

    def test_a_plain_crew_member_still_gets_403_and_no_link(self):
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("crew_days")).status_code, 403)
        self.assertNotContains(self.client.get(reverse("myday")), 'href="' + reverse("crew_days") + '"')
        self.assertNotContains(self.client.get(reverse("myday"), {"as": self.bo.pk}), "Bo Laborer&rsquo;s day")
