"""Tests: customers search."""
# ruff: noqa
from .common import (
    Communication,
    Contact,
    Crew,
    DashboardBase,
    Decimal,
    Employee,
    Estimate,
    InsuranceClaim,
    Invoice,
    InvoiceLine,
    Job,
    MONDAY,
    MeasurementReport,
    MyDayBase,
    Note,
    Payment,
    Permission,
    PipelineTestBase,
    Property,
    SavedFilter,
    ScheduleEntry,
    TimeEntry,
    VisitListBase,
    _json,
    at,
    att,
    cu,
    dash,
    date,
    dir_,
    dsheet,
    get_user_model,
    gsearch,
    myday,
    override_settings,
    reverse,
    sfmod,
    timedelta,
    timezone,
)


class CustomerPageTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.j = self.job("contracted", name="Hayes", address="12 Oak St", contract_total_cents=1000000, sold_at=date(2026, 9, 1))
        self.contact = self.j.primary_contact
        self.contact.phone = "501-555-0100"
        self.contact.save()
        self.site = self.j.site

    def invoice(self, job, cents_, paid=0, status="sent"):
        inv = Invoice.objects.create(job=job, kind="final", status=status)
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=1, unit_price_cents=cents_)
        if paid:
            Payment.objects.create(invoice=inv, method="check", amount_cents=paid, received_at=date(2026, 9, 5))
        return inv

    def test_money_formatting(self):
        self.assertEqual([cu.money(x) for x in (0, 5, 1234500, 1234567, -250)], ["0.00", "0.05", "12,345.00", "12,345.67", "-2.50"])

    def test_tiles_are_computed_from_invoices_and_payments(self):
        self.invoice(self.j, 600000, paid=250000)
        self.invoice(self.j, 999999, status="void")  # void invoices don't count
        lost = self.job("lost", name="Hayes", address="12 Oak St", contract_total_cents=777700, sold_at=date(2026, 8, 1))
        t = cu.build_customer(self.contact)["tiles"]
        self.assertEqual((t["jobs"], t["open"], t["sold"], t["invoiced"], t["collected"], t["balance"]), (2, 1, 1000000, 600000, 250000, 350000))

    def test_only_this_customers_data_is_included(self):
        other = self.job("lead", name="Other Person", address="9 Elm")
        self.invoice(other, 123400)
        Communication.objects.create(job=other, contact=other.primary_contact, channel="sms", direction="in", body="x", sent_at=timezone.now())
        d = cu.build_customer(self.contact)
        self.assertEqual([j.pk for j in d["jobs"]], [self.j.pk])
        self.assertEqual((d["tiles"]["invoiced"], d["comms"]), (0, []))

    def test_properties_group_their_jobs_and_latest_report(self):
        second = Property.objects.create(contact=self.contact, address="500 Lake Rd", city="Conway")
        j2 = Job.objects.create(site=second, primary_contact=self.contact, stage=self.s["lead"])
        MeasurementReport.objects.create(job=self.j, provider="eagleview", total_squares=Decimal("32.5"), predominant_pitch="6/12")
        rows = {r["prop"].pk: r for r in cu.build_customer(self.contact)["properties"]}
        self.assertEqual([j.pk for j in rows[self.site.pk]["jobs"]], [self.j.pk])
        self.assertEqual([j.pk for j in rows[second.pk]["jobs"]], [j2.pk])
        self.assertEqual(rows[self.site.pk]["report"].total_squares, Decimal("32.50"))
        self.assertIsNone(rows[second.pk]["report"])

    def test_schedule_splits_upcoming_and_past(self):
        now = timezone.now()
        ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=now + timedelta(days=2), ends_at=now + timedelta(days=2, hours=8))
        ScheduleEntry.objects.create(job=self.j, kind="tearoff", starts_at=now - timedelta(days=3), ends_at=now - timedelta(days=3) + timedelta(hours=8), status="done")
        ScheduleEntry.objects.create(job=self.j, kind="cleanup", starts_at=now + timedelta(days=4), ends_at=now + timedelta(days=4, hours=2), status="cancelled")
        d = cu.build_customer(self.contact)
        self.assertEqual([v.kind for v in d["upcoming"]], ["install"])
        self.assertEqual([v.kind for v in d["past"]], ["tearoff"])

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_aerial_without_key_is_a_satellite_link(self):
        a = cu.aerial_for(self.site)
        self.assertEqual(a["embed_url"], "")
        self.assertIn("google.com/maps/search", a["link"])
        self.assertFalse(a["exact"])
        self.site.latitude, self.site.longitude = Decimal("34.746500"), Decimal("-92.289600")
        a = cu.aerial_for(self.site)
        self.assertIn("basemap=satellite", a["link"])
        self.assertIn("34.746500", a["link"])
        self.assertTrue(a["exact"])

    @override_settings(GOOGLE_MAPS_API_KEY="TESTKEY")
    def test_aerial_with_key_embeds_satellite(self):
        a = cu.aerial_for(self.site)
        self.assertIn("embed/v1/place", a["embed_url"])
        self.assertIn("key=TESTKEY", a["embed_url"])
        self.assertIn("maptype=satellite", a["embed_url"])
        self.assertIn("12%20Oak%20St", a["embed_url"])

    def test_page_renders_and_escapes(self):
        self.contact.name = "<script>alert(1)</script> Hayes"
        self.contact.save()
        r = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "<script>alert(1)</script>")
        self.assertContains(r, "&lt;script&gt;")
        self.assertContains(r, "12 Oak St")
        self.assertContains(r, "Open satellite view")

    def test_empty_boxes_offer_add_buttons(self):
        from ..models import Contact
        lonely = Contact.objects.create(name="No Jobs Yet")
        html = self.client.get(reverse("customer_page", args=[lonely.pk])).content.decode()
        self.assertIn("+ Add a job", html)
        self.assertIn(f"primary_contact={lonely.pk}", html)
        self.assertNotIn("+ Add an invoice", html)                          # invoices start from a job
        self.assertIn("add a job first", html)

    def test_customer_with_one_job_and_no_invoices_gets_a_direct_invoice_button(self):
        html = self.client.get(reverse("customer_page", args=[self.contact.pk])).content.decode()
        self.assertIn("+ Add an invoice", html)
        self.assertIn(reverse("invoice_new", args=[self.j.pk]), html)
        self.assertNotIn("+ Add a job</a>", html)                           # the Jobs box has jobs

    def test_customer_with_several_jobs_goes_through_the_find_the_job_page(self):
        self.job("lead", name="Hayes", address="99 Pine St")
        html = self.client.get(reverse("customer_page", args=[self.contact.pk])).content.decode()
        self.assertIn(reverse("invoice_pick_job") + "?q=", html)

    def test_no_add_buttons_once_there_are_entries(self):
        self.invoice(self.j, 100000)
        html = self.client.get(reverse("customer_page", args=[self.contact.pk])).content.decode()
        self.assertNotIn("+ Add an invoice", html)

    def test_people_who_may_not_add_do_not_see_the_buttons(self):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Permission
        from ..models import Contact
        lonely = Contact.objects.create(name="No Jobs Yet")
        u = get_user_model().objects.create_user("viewer", "v@example.com", "pw", is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename="view_contact"))
        self.client.force_login(u)
        html = self.client.get(reverse("customer_page", args=[lonely.pk])).content.decode()
        self.assertNotIn("+ Add a job", html)

    def test_page_shows_balance_warning_and_links(self):
        self.invoice(self.j, 600000, paid=250000)
        r = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertContains(r, "3,500.00")
        self.assertContains(r, "outstanding")
        self.assertContains(r, f"primary_contact={self.contact.pk}")
        self.assertContains(r, reverse("admin:core_job_change", args=[self.j.pk]))

    def test_top_cards_are_links_to_the_jobs_and_invoices_lists(self):
        self.invoice(self.j, 600000, paid=250000)
        self.invoice(self.j, 999999, status="void")
        html = self.client.get(reverse("customer_page", args=[self.contact.pk])).content.decode()
        self.assertEqual(html.count('href="#jobs-card"'), 1)           # r375: the Jobs tab (the money tiles became the summary)
        self.assertEqual(html.count('href="#invoices-card"'), 2)       # the Invoices tab, and "See invoices" on the balance under Needs attention
        self.assertIn('id="jobs-card"', html)
        self.assertIn('id="invoices-card"', html)
        rows = cu.build_customer(self.contact)["invoice_rows"]
        self.assertEqual([(r["total"], r["paid"], r["balance"]) for r in rows], [(600000, 250000, 350000)])   # void is left out

    def test_money_cards_are_plain_without_invoice_permission(self):
        u = get_user_model().objects.create_user("viewer", "v@example.com", "pw", is_staff=True)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=["view_contact", "view_job", "view_property", "view_scheduleentry", "view_note"]))
        self.client.force_login(u)
        html = self.client.get(reverse("customer_page", args=[self.contact.pk])).content.decode()
        self.assertIn('href="#jobs-card"', html)
        self.assertNotIn('href="#invoices-card"', html)
        self.assertNotIn('id="invoices-card"', html)

    def test_comms_do_not_leak_into_the_admin_messages_banner(self):
        Communication.objects.create(job=self.j, contact=self.contact, channel="sms", direction="in", body="hi", sent_at=timezone.now())
        r = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertEqual(list(r.context["messages"]), [])
        self.assertEqual(len(r.context["comms"]), 1)

    def test_missing_and_permissions(self):
        self.assertEqual(self.client.get(reverse("customer_page", args=[99999])).status_code, 404)
        nobody = get_user_model().objects.create_user("n", "n@example.com", "pw", is_staff=True)
        c = self.client_class(); c.force_login(nobody)
        self.assertEqual(c.get(reverse("customer_page", args=[self.contact.pk])).status_code, 403)
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(codename__in=["view_contact", "view_job", "view_property"]))
        c2 = self.client_class(); c2.force_login(viewer)
        r = c2.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Edit contact")
        self.assertNotContains(r, "+ New job")

    def test_contact_list_and_change_page_link_to_it(self):
        r = self.client.get(reverse("admin:core_contact_changelist"))
        self.assertContains(r, reverse("customer_page", args=[self.contact.pk]))
        r = self.client.get(reverse("admin:core_contact_change", args=[self.contact.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "customer-page")

    def test_panels_link_to_the_customer_page(self):
        d = self.client.get(reverse("pipeline_job_detail", args=[self.j.pk])).json()
        self.assertEqual(d["customer_url"], reverse("customer_page", args=[self.contact.pk]))
        v = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=at(MONDAY, 7), ends_at=at(MONDAY, 15))
        d = self.client.get(reverse("schedule_entry_detail", args=[v.pk])).json()
        self.assertEqual(d["customer_url"], reverse("customer_page", args=[self.contact.pk]))


class LogEntryTests(PipelineTestBase):
    """Logging notes and calls from the customer page and the side panels."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.j = self.job("estimate", name="Hayes", address="12 Oak St")
        self.contact = self.j.primary_contact
        self.url = reverse("log_add")

    def post(self, data, url=None):
        import json as _json
        return self.client.post(url or self.url, _json.dumps(data), content_type="application/json")

    def test_add_note(self):
        from ..models import Note
        r = self.post({"type": "note", "body": "  Dog in back yard.  ", "job": self.j.pk})
        self.assertTrue(r.json()["ok"])
        n = Note.objects.get()
        self.assertEqual((n.body, n.job_id, n.author_id), ("Dog in back yard.", self.j.pk, self.boss.pk))
        self.assertEqual(r.json()["undo"], {"kind": "note", "id": n.pk})

    def test_note_needs_job_and_text(self):
        self.assertIn("job", self.post({"type": "note", "body": "x", "contact": self.contact.pk}).json()["error"].lower())
        self.assertIn("Write something", self.post({"type": "note", "body": "   ", "job": self.j.pk}).json()["error"])

    def test_calls_texts_emails_record_channel_direction_and_time(self):
        for typ, ch, d in [("call:in", "call", "in"), ("call:out", "call", "out"), ("sms:in", "sms", "in"), ("email:out", "email", "out")]:
            self.assertTrue(self.post({"type": typ, "body": "hi", "job": self.j.pk}).json()["ok"], typ)
            c = Communication.objects.latest("pk")
            self.assertEqual((c.channel, c.direction, c.contact_id, c.job_id), (ch, d, self.contact.pk, self.j.pk))
            self.assertLess(abs((timezone.now() - c.sent_at).total_seconds()), 30)

    def test_call_with_customer_only_and_empty_body_is_fine(self):
        self.assertTrue(self.post({"type": "call:out", "body": "", "contact": self.contact.pk, "job": None}).json()["ok"])
        c = Communication.objects.get()
        self.assertEqual((c.job_id, c.contact_id, c.body), (None, self.contact.pk, ""))

    def test_job_must_belong_to_the_customer(self):
        other = self.job("lead", name="Other", address="9 Elm")
        r = self.post({"type": "call:in", "body": "x", "contact": self.contact.pk, "job": other.pk})
        self.assertFalse(r.json()["ok"])
        self.assertEqual(Communication.objects.count(), 0)

    def test_bad_input_is_rejected_not_crashed(self):
        for data in [{}, {"type": "bogus"}, {"type": "note", "body": "x", "job": 99999}, {"type": "note", "body": "x", "job": True},
                     {"type": "note", "body": "x", "job": "1"}, {"type": "call:in", "contact": 99999}, {"type": "call:in"},
                     {"type": "note", "body": "x" * 5001, "job": self.j.pk}, {"type": "note", "body": 5, "job": self.j.pk}]:
            r = self.post(data)
            self.assertEqual(r.status_code, 400, data)
            self.assertFalse(r.json()["ok"])
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_permissions_are_per_kind(self):
        from django.contrib.auth.models import Permission
        clerk = get_user_model().objects.create_user("clerk", password="pw", is_staff=True)
        clerk.user_permissions.add(*Permission.objects.filter(codename__in=["add_note", "view_contact"]))
        self.client.force_login(clerk)
        self.assertTrue(self.post({"type": "note", "body": "ok", "job": self.j.pk}).json()["ok"])
        r = self.post({"type": "call:in", "body": "no", "job": self.j.pk})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(Communication.objects.count(), 0)
        page = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertIn(b'"note"', page.content)
        self.assertNotIn(b"call:in", page.content)

    def test_no_permissions_means_no_form_offered(self):
        viewer = get_user_model().objects.create_user("v", "v@example.com", "pw", is_staff=True)
        from django.contrib.auth.models import Permission
        viewer.user_permissions.add(Permission.objects.get(codename="view_contact"))
        self.client.force_login(viewer)
        page = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertNotContains(page, "Log a note or call")
        self.assertEqual(self.post({"type": "note", "body": "x", "job": self.j.pk}).status_code, 403)

    def test_undo_removes_only_recent_entries(self):
        from ..models import Note
        n = self.post({"type": "note", "body": "oops", "job": self.j.pk}).json()["undo"]
        self.assertTrue(self.post(n, reverse("log_undo")).json()["ok"])
        self.assertEqual(Note.objects.count(), 0)
        self.assertTrue(self.post(n, reverse("log_undo")).json()["ok"])  # twice is harmless
        old = Note.objects.create(job=self.j, body="old")
        Note.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(hours=2))
        r = self.post({"kind": "note", "id": old.pk}, reverse("log_undo"))
        self.assertFalse(r.json()["ok"])
        self.assertEqual(Note.objects.count(), 1)
        self.assertFalse(self.post({"kind": "x", "id": 1}, reverse("log_undo")).json()["ok"])

    def test_entries_show_in_the_admin_history(self):
        from django.contrib.admin.models import LogEntry
        self.post({"type": "note", "body": "hello", "job": self.j.pk})
        self.assertEqual(LogEntry.objects.count(), 1)

    def test_panels_return_ids_and_a_merged_log_newest_first(self):
        from ..models import Note
        Note.objects.create(job=self.j, body="first")
        Communication.objects.create(job=self.j, contact=self.contact, channel="call", direction="in", body="second", sent_at=timezone.now() + timedelta(minutes=1))
        v = self.client.get(reverse("pipeline_job_detail", args=[self.j.pk])).json()
        self.assertEqual((v["job_id"], v["contact_id"]), (self.j.pk, self.contact.pk))
        self.assertEqual([(i["type"], i["text"]) for i in v["log"]], [("Call", "second"), ("Note", "first")])
        self.assertEqual(v["log"][0]["dir"], "in")
        # the visit panel gets the same
        stamp = timezone.now() + timedelta(days=1)
        e = ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=stamp, ends_at=stamp + timedelta(hours=4))
        v2 = self.client.get(reverse("schedule_entry_detail", args=[e.pk])).json()
        self.assertEqual((v2["job_id"], v2["contact_id"], len(v2["log"])), (self.j.pk, self.contact.pk, 2))

    def test_new_entries_appear_on_the_customer_page(self):
        self.post({"type": "sms:out", "body": "Crew arrives 8am", "job": self.j.pk})
        self.post({"type": "note", "body": "Gate code 4411", "job": self.j.pk})
        page = self.client.get(reverse("customer_page", args=[self.contact.pk]))
        self.assertContains(page, "Crew arrives 8am")
        self.assertContains(page, "Gate code 4411")
        self.assertContains(page, 'id="cp-live"')

    def test_boards_carry_the_log_settings(self):
        for name in ("schedule_board", "pipeline_board"):
            page = self.client.get(reverse(name))
            self.assertContains(page, 'id="bk-log"')
            self.assertContains(page, "Call - they called us")


class DirectoryTests(PipelineTestBase):
    """Customers page: parent/child rows and the smart search."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.hayes = self.job("estimate", name="Pat Hayes", address="12 Oak St")
        self.hayes.primary_contact.phone = "(501) 555-0142"
        self.hayes.primary_contact.email = "pat@example.com"
        self.hayes.primary_contact.save()
        self.hayes2 = self.job("contracted", name="Pat Hayes", address="40 Elm Ct")
        self.lee = self.job("lead", name="Dana Lee", address="9 Oak St")
        self.old = self.job("paid", name="Old Timer", address="1 Pine Rd")

    def names(self, **kw):
        return [c.name for c in dir_.build_directory(**kw).customers]

    def test_customers_are_parents_with_their_jobs_as_children(self):
        d = dir_.build_directory()
        hayes = next(c for c in d.customers if c.name == "Pat Hayes")
        self.assertEqual(sorted(j.number for j in hayes.jobs), sorted([self.hayes.job_number, self.hayes2.job_number]))
        self.assertEqual(d.total, 3)
        self.assertEqual(hayes.open_count, 2)
        self.assertEqual(next(c for c in d.customers if c.name == "Old Timer").open_count, 0)

    def test_search_by_name_address_job_number_email(self):
        self.assertEqual(self.names(q="hayes"), ["Pat Hayes"])
        self.assertEqual(sorted(self.names(q="oak")), ["Dana Lee", "Pat Hayes"])
        self.assertEqual(self.names(q=self.lee.job_number.lower()), ["Dana Lee"])
        self.assertEqual(self.names(q="pat@example"), ["Pat Hayes"])
        self.assertEqual(self.names(q="zzz"), [])

    def test_phone_matches_whatever_the_formatting(self):
        for q in ("5015550142", "501-555-0142", "555 0142", "(501) 555"):
            self.assertEqual(self.names(q=q), ["Pat Hayes"], q)
        taken = " ".join(Job.objects.values_list("job_number", flat=True))       # job numbers are J + the database id, which differs from run to run
        two = next(d for d in ("99", "88", "77", "66", "33") if d not in taken)
        self.assertEqual(self.names(q=two), [])           # too short to count as a phone fragment, and nothing else has it

    def test_all_words_must_match_somewhere_on_the_customer(self):
        self.assertEqual(self.names(q="hayes elm"), ["Pat Hayes"])
        self.assertEqual(self.names(q="lee elm"), [])
        self.assertEqual(self.names(q="HAYES   oak"), ["Pat Hayes"])   # case and spacing don't matter

    def test_claim_number_finds_the_customer_and_marks_the_job(self):
        from ..models import InsuranceClaim
        InsuranceClaim.objects.create(job=self.lee, carrier="State Farm", claim_number="CL-778899")
        d = dir_.build_directory(q="778899")
        self.assertEqual([c.name for c in d.customers], ["Dana Lee"])
        self.assertTrue(d.customers[0].jobs[0].hit)

    def test_matching_job_is_highlighted_and_customer_opens(self):
        d = dir_.build_directory(q="elm")
        c = d.customers[0]
        self.assertEqual([j.number for j in c.jobs if j.hit], [self.hayes2.job_number])
        self.assertTrue(c.child_hit and c.expanded)

    def test_name_only_match_is_collapsed_when_there_are_many_results(self):
        for i in range(12):
            self.job("lead", name=f"Smith {i}", address=f"{i} Birch Ln")
        d = dir_.build_directory(q="smith")
        self.assertEqual(d.total, 12)
        self.assertFalse(d.all_open)
        self.assertFalse(any(c.expanded for c in d.customers))
        self.assertTrue(dir_.build_directory(q="hayes").all_open)   # few results: open them all

    def test_best_matches_rank_first(self):
        church = self.job("lead", name="Oak Ridge Church", address="500 Main")
        long_ago = timezone.now() - timedelta(days=700)          # least recent, so only the ranking can put it first
        Job.objects.filter(pk=church.pk).update(created_at=long_ago)
        Contact.objects.filter(pk=church.primary_contact_id).update(created_at=long_ago)
        self.assertEqual(self.names(q="oak")[0], "Oak Ridge Church")    # name starts with it, beats an address hit
        self.assertEqual(self.names(q="oak")[1:], ["Dana Lee", "Pat Hayes"])   # then the rest, most recent first

    def test_upcoming_visits_listed_under_the_job_and_filter_works(self):
        stamp = timezone.now() + timedelta(days=2)
        ScheduleEntry.objects.create(job=self.hayes, kind="install", starts_at=stamp, ends_at=stamp + timedelta(hours=6))
        ScheduleEntry.objects.create(job=self.lee, kind="tearoff", status="done", starts_at=stamp, ends_at=stamp + timedelta(hours=6))
        past = timezone.now() - timedelta(days=3)
        ScheduleEntry.objects.create(job=self.lee, kind="inspection", starts_at=past, ends_at=past + timedelta(hours=1))
        d = dir_.build_directory()
        hayes = next(c for c in d.customers if c.name == "Pat Hayes")
        job = next(j for j in hayes.jobs if j.id == self.hayes.pk)
        self.assertEqual([v.kind for v in job.visits], ["Install"])
        self.assertTrue(hayes.next_visit)
        self.assertEqual(next(c for c in d.customers if c.name == "Dana Lee").next_visit, "")   # done/past visits don't count
        self.assertEqual(self.names(upcoming_only=True), ["Pat Hayes"])

    def test_open_filter_hides_customers_with_only_closed_jobs(self):
        self.assertNotIn("Old Timer", self.names(open_only=True))
        self.assertIn("Old Timer", self.names())

    def test_property_without_a_job_still_shows(self):
        Property.objects.create(contact=self.lee.primary_contact, address="77 Spare Ln", city="Little Rock")
        c = next(c for c in dir_.build_directory().customers if c.name == "Dana Lee")
        self.assertEqual(c.empty_properties, ["77 Spare Ln, Little Rock"])
        self.assertEqual(self.names(q="spare"), ["Dana Lee"])

    def test_customer_with_nothing_yet(self):
        Contact.objects.create(name="Brand New")
        self.assertIn("Brand New", self.names(q="brand"))

    def test_paging_and_sorting(self):
        for i in range(5):
            Contact.objects.create(name=f"Zed {i}")
        d = dir_.build_directory(per_page=3, sort="name")
        self.assertEqual((d.total, d.pages, len(d.customers)), (8, 3, 3))
        self.assertEqual([c.name for c in d.customers], sorted(c.name for c in d.customers))
        self.assertEqual(dir_.build_directory(per_page=3, page=99).page, 3)       # out-of-range page is clamped
        self.assertEqual(dir_.build_directory(per_page=3, page=-4).page, 1)

    def test_view_renders_and_is_permissioned(self):
        r = self.client.get(reverse("customer_directory"), {"q": "oak", "page": "abc"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Pat Hayes")
        self.assertContains(r, 'class="cd-job hit"')
        self.assertContains(r, 'id="cd-live"')
        nobody = get_user_model().objects.create_user("n", "n@example.com", "pw", is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.client.get(reverse("customer_directory")).status_code, 403)

    def test_html_in_data_is_escaped(self):
        Contact.objects.create(name="<script>alert(1)</script>")
        r = self.client.get(reverse("customer_directory"), {"q": "script"})
        self.assertNotContains(r, "<script>alert(1)</script>")

    def test_admin_searches_reach_addresses_and_job_numbers(self):
        r = self.client.get(reverse("admin:core_contact_changelist"), {"q": "Elm Ct"})
        self.assertContains(r, "Pat Hayes")
        r = self.client.get(reverse("admin:core_contact_changelist"), {"q": self.lee.job_number})
        self.assertContains(r, "Dana Lee")
        stamp = timezone.now() + timedelta(days=1)
        ScheduleEntry.objects.create(job=self.lee, kind="install", starts_at=stamp, ends_at=stamp + timedelta(hours=4))
        r = self.client.get(reverse("admin:core_scheduleentry_changelist"), {"q": "9 Oak"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, self.lee.job_number)
        r = self.client.get(reverse("admin:core_scheduleentry_changelist"), {"q": "Hayes"})
        self.assertNotContains(r, self.lee.job_number)


class QuickLinkTests(VisitListBase):
    """Tap-to-call/text/email/Maps links and the clickable Jobs list."""

    def test_link_builders(self):
        from .. import links
        self.assertEqual(links.tel("(501) 555-0142"), "tel:5015550142")
        self.assertEqual(links.tel("+1 501 555 0142"), "tel:+15015550142")
        self.assertEqual(links.sms("501-555-0142"), "sms:5015550142")
        self.assertEqual((links.tel("12"), links.tel(""), links.tel(None), links.sms("n/a")), ("", "", "", ""))
        self.assertEqual((links.mail("a@b.com"), links.mail("nope"), links.mail("")), ("mailto:a@b.com", "", ""))
        self.assertIn("query=12%20Oak%20St%2C%20Little%20Rock", links.maps("12 Oak St,  Little Rock"))
        self.assertEqual(links.maps(" "), "")
        self.assertEqual(str(links.phone_html("")), "")
        self.assertEqual(str(links.phone_html("call me")), "call me")        # no digits: plain text, no broken link
        self.assertIn("sms:5015550142", links.phone_html("501-555-0142"))
        for html in (links.phone_html("501-555-0142"), links.email_html("a@b.com"), links.maps_html("12 Oak St")):
            self.assertNotIn("&quot;", html)                    # the styling attributes are real attributes, not escaped text
            self.assertIn('class="text-primary-600', html)

    def test_jobs_list_links_job_and_customer(self):
        r = self.client.get(reverse("admin:core_job_changelist"))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn(reverse("customer_page", args=[self.hayes.primary_contact_id]), html)
        self.assertIn(reverse("admin:core_job_change", args=[self.hayes.pk]), html)
        self.assertIn("tel:5015550142", html)
        self.assertEqual(html.count(f'href="{reverse("admin:core_job_change", args=[self.hayes.pk])}"') >= 2, True)   # number and address

    def test_jobs_list_sorts_by_customer(self):
        r = self.client.get(reverse("admin:core_job_changelist") + "?o=3")
        self.assertEqual(r.status_code, 200)

    def test_contacts_list_has_call_text_email(self):
        c = self.hayes.primary_contact
        c.email = "pat@example.com"
        c.save()
        html = self.client.get(reverse("admin:core_contact_changelist")).content.decode()
        for needle in ("tel:5015550142", "sms:5015550142", "mailto:pat@example.com"):
            self.assertIn(needle, html)

    def test_contacts_list_survives_blank_and_odd_values(self):
        Contact.objects.create(name="No Details")
        Contact.objects.create(name="Odd", phone="ext 5", email="not-an-email")
        r = self.client.get(reverse("admin:core_contact_changelist"))
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('href="mailto:not-an-email"', r.content.decode())

    def test_directory_and_customer_page_links(self):
        c = self.hayes.primary_contact
        c.email = "pat@example.com"
        c.save()
        d = self.client.get(reverse("customer_directory")).content.decode()
        for needle in ("tel:5015550142", "sms:5015550142", "mailto:pat@example.com", "google.com/maps/search"):
            self.assertIn(needle, d)
        p = self.client.get(reverse("customer_page", args=[c.pk])).content.decode()
        for needle in ("tel:5015550142", "sms:5015550142", "mailto:pat@example.com", "google.com/maps/search"):
            self.assertIn(needle, p)

    def test_visit_list_has_popup_hooks_and_links(self):
        v = self.visit(self.hayes, "install", 2, crew=self.crew_a)
        r = self.client.get(reverse("visit_list"))
        html = r.content.decode()
        self.assertIn(f'data-detail-url="{reverse("schedule_entry_detail", args=[0])}"', html)
        self.assertIn(f'class="vl-open" data-id="{v.pk}"', html)
        self.assertIn("tel:5015550142", html)
        self.assertIn("google.com/maps/search", html)
        # the pop-up reads the existing detail endpoint, which has what it shows
        d = self.client.get(reverse("schedule_entry_detail", args=[v.pk])).json()
        for key in ("phone", "address", "job_url", "customer_url", "edit_url", "when", "notes", "can_edit"):
            self.assertIn(key, d)


class NeedsAttentionTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.crew = Crew.objects.create(name="Crew A")
        self.crew2 = Crew.objects.create(name="Crew B")
        self.hayes = self.job("scheduled", name="Hayes", address="1 Main")
        self.lee = self.job("scheduled", name="Lee", address="2 Elm")

    def visit(self, job, start_h, hours=4, **kw):
        s = self.now + timedelta(hours=start_h)
        return ScheduleEntry.objects.create(job=job, kind=kw.pop("kind", "install"), starts_at=s, ends_at=s + timedelta(hours=hours), **kw)

    def items(self, **flags):
        d = dash.build_dashboard("month", today=timezone.localdate())
        base = dict(schedule=True, pipeline=True, money=True, time_clock=True, now=self.now)
        base.update(flags)
        return {i["key"]: i for i in att.build_attention(d, **base)}

    def test_all_clear_when_nothing_is_wrong(self):
        self.visit(self.hayes, 24, assigned_crew=self.crew)
        self.assertEqual(self.items(), {})

    def test_unassigned_visit_is_flagged_but_deliveries_are_not(self):
        self.visit(self.hayes, 24)
        self.visit(self.lee, 30, kind="delivery")
        self.assertEqual(self.items()["unassigned"]["count"], 1)

    def test_double_booked_crew_and_person(self):
        self.visit(self.hayes, 24, assigned_crew=self.crew)
        self.visit(self.lee, 26, assigned_crew=self.crew)               # overlaps the first
        self.visit(self.lee, 60, assigned_crew=self.crew2)
        self.visit(self.hayes, 64, assigned_crew=self.crew2, status="cancelled")   # a cancelled visit never clashes
        item = self.items()["double_booked"]
        self.assertEqual(item["count"], 1)
        self.assertIn("Crew A", item["names"])
        emp = Employee.objects.create(name="Marcus", role="crew")
        a, b = self.visit(self.hayes, 100, assigned_crew=self.crew), self.visit(self.lee, 101, assigned_crew=self.crew2)
        a.employees.add(emp)
        b.employees.add(emp)
        self.assertEqual(self.items()["double_booked"]["count"], 2)

    def test_double_booked_link_opens_the_schedule_on_the_clash_week(self):
        # The alert used to always point at today's board, which could be the wrong week for a clash
        # up to 14 days out; it now opens the board already snapped to the Monday of the clash.
        from .. import schedule as sched
        self.visit(self.hayes, 24, assigned_crew=self.crew)
        clash = self.visit(self.lee, 26, assigned_crew=self.crew)
        item = self.items(urls={"schedule": "/app/schedule/"})["double_booked"]
        expected = sched.snap_to_monday(timezone.localtime(clash.starts_at).date())
        self.assertEqual(item["url"], f"/app/schedule/?start={expected.isoformat()}")

    def test_back_to_back_visits_are_not_double_booked(self):
        self.visit(self.hayes, 24, hours=4, assigned_crew=self.crew)
        self.visit(self.lee, 28, hours=4, assigned_crew=self.crew)
        self.assertNotIn("double_booked", self.items())

    def test_visits_that_passed_without_being_closed_out(self):
        old = self.visit(self.hayes, -30, assigned_crew=self.crew)
        self.visit(self.lee, -50, assigned_crew=self.crew, status="done")
        self.visit(self.lee, -24 * 40, assigned_crew=self.crew)         # ancient history is not nagged about
        self.assertEqual(self.items()["not_closed"]["count"], 1)
        old.status = "done"
        old.save()
        self.assertNotIn("not_closed", self.items())

    def test_old_unanswered_estimates_count_once_per_estimate_not_per_tier(self):
        for tier in ("good", "better"):
            Estimate.objects.create(job=self.hayes, version=1, tier=tier, status="sent", sent_at=self.now - timedelta(days=9))
        Estimate.objects.create(job=self.lee, version=1, status="sent", sent_at=self.now - timedelta(days=2))
        item = self.items()["estimates"]
        self.assertEqual((item["count"], item["names"]), (1, "Hayes"))

    def test_overdue_invoice_and_stale_jobs(self):
        self.invoice(self.hayes, 100000, due=timezone.localdate() - timedelta(days=3))
        self.invoice(self.lee, 100000, due=timezone.localdate() + timedelta(days=3))
        self.assertEqual(self.items()["overdue"]["count"], 1)

    def test_forgot_to_clock_out_and_hours_waiting(self):
        emp = Employee.objects.create(name="Dee", role="crew")
        entry = TimeEntry.objects.create(employee=emp, job=self.hayes, clock_in=self.now - timedelta(hours=20))
        item = self.items()["forgot_clock_out"]
        self.assertEqual((item["count"], item["names"]), (1, "Dee"))
        entry.clock_in = self.now - timedelta(hours=3)
        entry.save()
        self.assertNotIn("forgot_clock_out", self.items())
        emp2 = Employee.objects.create(name="Jo", role="crew")
        TimeEntry.objects.create(employee=emp2, job=self.hayes, clock_in=self.now - timedelta(hours=9), clock_out=self.now - timedelta(hours=1))
        self.assertEqual(self.items()["approve_hours"]["count"], 1)

    def test_groups_the_viewer_cannot_see_are_not_checked(self):
        self.visit(self.hayes, 24)
        self.invoice(self.hayes, 100000, due=timezone.localdate() - timedelta(days=3))
        self.assertEqual(sorted(self.items(schedule=False, time_clock=False, pipeline=False)), ["overdue"])
        self.assertEqual(sorted(self.items(money=False, time_clock=False, pipeline=False)), ["unassigned"])

    def test_dashboard_shows_the_card_and_its_links(self):
        self.visit(self.hayes, 24)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('id="db-need"', html)
        self.assertIn('data-need="unassigned"', html)
        self.assertIn("unassigned=1", html)

    def test_dashboard_says_all_clear(self):
        est = Employee.objects.create(name="Est Imator", role="sales")
        Job.objects.update(sales_rep=est)                      # an open job with no estimator is its own Needs-attention item (core/job_people.py)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn("All clear", html)

    def test_every_link_on_the_card_opens(self):
        emp = Employee.objects.create(name="Dee", role="crew")
        TimeEntry.objects.create(employee=emp, job=self.hayes, clock_in=self.now - timedelta(hours=20))
        TimeEntry.objects.create(employee=Employee.objects.create(name="Jo", role="crew"), job=self.hayes, clock_in=self.now - timedelta(hours=9), clock_out=self.now - timedelta(hours=1))
        self.visit(self.hayes, 24)
        self.visit(self.hayes, -30, assigned_crew=self.crew)
        Estimate.objects.create(job=self.hayes, status="sent", sent_at=self.now - timedelta(days=9))
        self.invoice(self.hayes, 100000, due=timezone.localdate() - timedelta(days=3))
        import re
        html = self.client.get(reverse("dashboard")).content.decode()
        hrefs = re.findall(r'<a class="db-btn" href="([^"]+)" aria-label="Open: ', html)          # r376: each item's Open button
        self.assertGreaterEqual(len(hrefs), 6)
        for h in hrefs:
            self.assertEqual(self.client.get(h).status_code, 200, h)

    def test_limited_user_only_sees_their_own_groups(self):
        self.visit(self.hayes, 24)
        self.limited_user("view_job", "view_contact")
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertNotIn('data-need="unassigned"', html)


class GlobalSearchTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.hayes = self.job("contracted", name="Pat Hayes", address="12 Oak St")
        self.hayes.primary_contact.phone = "(501) 555-0142"
        self.hayes.primary_contact.email = "pat@example.com"
        self.hayes.primary_contact.save()
        self.lee = self.job("scheduled", name="Dana Lee", address="9 Oak St")

    def titles(self, q, **kw):
        r = gsearch.search(q, **kw)
        return [x["title"] for x in r["customers"]], [x["title"] for x in r["jobs"]]

    def test_finds_by_name_phone_email_address_and_job_number(self):
        n = self.hayes.job_number
        for q in ("hayes", "555 0142", "5550142", "pat@example", "12 oak", n):
            c, j = self.titles(q)
            self.assertIn("Pat Hayes", c, q)
            self.assertTrue(any(t.startswith(n) for t in j), q)

    def test_every_word_must_match(self):
        self.assertEqual(self.titles("oak")[0], ["Dana Lee", "Pat Hayes"])
        self.assertEqual(self.titles("dana oak")[0], ["Dana Lee"])
        self.assertEqual(self.titles("dana elm"), ([], []))

    def test_short_or_blank_queries_return_nothing(self):
        for q in ("", " ", "a", None):
            self.assertEqual(self.titles(q), ([], []))

    def test_claim_number_finds_the_job(self):
        InsuranceClaim.objects.create(job=self.hayes, carrier="State Farm", claim_number="CLM-77881")
        c, j = self.titles("77881")
        self.assertEqual(c, ["Pat Hayes"])
        self.assertEqual(len(j), 1)

    def test_a_group_is_left_out_when_not_allowed(self):
        self.assertEqual(self.titles("hayes", customers=False)[0], [])
        self.assertEqual(self.titles("hayes", jobs=False)[1], [])

    def test_exact_job_number_ranks_first(self):
        c, j = self.titles(self.lee.job_number)
        self.assertTrue(j[0].startswith(self.lee.job_number))

    def test_palette_endpoint_returns_customers_and_jobs_with_links(self):
        r = self.client.get(reverse("admin:search") + "?s=hayes")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn(reverse("customer_page", args=[self.hayes.primary_contact_id]), html)
        self.assertIn(reverse("job_overview", args=[self.hayes.pk]), html)

    def test_palette_finds_a_customer_added_a_moment_ago(self):
        self.client.get(reverse("admin:search") + "?s=zed")
        self.job("lead", name="Zed Newperson", address="1 New St")
        self.assertIn("Zed Newperson", self.client.get(reverse("admin:search") + "?s=zed").content.decode())

    def test_palette_hides_what_the_user_may_not_see(self):
        u = get_user_model().objects.create_user("nojobs", password="pw", is_staff=True)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=["view_contact"]))
        self.client.force_login(u)
        html = self.client.get(reverse("admin:search") + "?s=hayes").content.decode()
        self.assertIn(reverse("customer_page", args=[self.hayes.primary_contact_id]), html)
        self.assertNotIn(reverse("admin:core_job_change", args=[self.hayes.pk]), html)
        u.user_permissions.clear()
        self.assertNotIn("Pat Hayes", self.client.get(reverse("admin:search") + "?s=hayes").content.decode())


class SearchMoreGroupsTests(GlobalSearchTests):
    """r89: estimates, invoices and notes are searchable too, and shown only to people who may see them."""
    def setUp(self):
        super().setUp()
        self.est = Estimate.objects.create(job=self.hayes, version=2)
        self.inv = Invoice.objects.create(job=self.hayes, kind="final", status="sent")
        self.note = Note.objects.create(job=self.hayes, author=self.boss, body="Gate code is 4471, dog in the back yard")
        self.all = dict(estimates=True, invoices=True, notes=True)

    def test_estimate_number_finds_it(self):
        n = f"{self.hayes.job_number}-2"
        r = gsearch.search(n, **self.all)
        self.assertEqual([x["id"] for x in r["estimates"]], [self.est.pk])

    def test_invoice_number_finds_it(self):
        r = gsearch.search(f"INV-{self.inv.pk:04d}", **self.all)
        self.assertEqual([x["id"] for x in r["invoices"]], [self.inv.pk])

    def test_note_text_finds_the_job_note_with_a_snippet(self):
        r = gsearch.search("gate code", **self.all)
        self.assertEqual(len(r["notes"]), 1)
        self.assertIn("4471", r["notes"][0]["title"])
        self.assertEqual(r["notes"][0]["job_id"], self.hayes.pk)

    def test_job_number_change_notes_are_not_listed_as_notes(self):
        Note.objects.create(job=self.hayes, author=self.boss, body="Job number changed from OLD-1 to NEW-2")
        self.assertEqual(gsearch.search("OLD-1", **self.all)["notes"], [])

    def test_groups_are_off_unless_asked_for(self):
        r = gsearch.search("hayes")
        self.assertEqual((r["estimates"], r["invoices"], r["notes"]), ([], [], []))

    def test_results_page_lists_every_group(self):
        html = self.client.get(reverse("search_page") + "?q=hayes").content.decode()
        for want in ("Customers", "Jobs", "Estimates", "Invoices", f"INV-{self.inv.pk:04d}"):
            self.assertIn(want, html)
        self.assertIn("Gate code", self.client.get(reverse("search_page") + "?q=gate").content.decode())

    def test_results_page_says_when_nothing_found(self):
        self.assertIn("sr-none", self.client.get(reverse("search_page") + "?q=zzzzqq").content.decode())

    def test_limited_login_does_not_see_money_or_notes(self):
        u = get_user_model().objects.create_user("lim", password="pw", is_staff=True)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=["view_contact", "view_job"]))
        self.client.force_login(u)
        html = self.client.get(reverse("search_page") + "?q=hayes").content.decode()
        self.assertNotIn(f"INV-{self.inv.pk:04d}", html)
        self.assertNotIn("Estimates (", html)
        self.assertNotIn("Gate code", self.client.get(reverse("search_page") + "?q=gate").content.decode())
        pal = self.client.get(reverse("admin:search") + "?s=hayes").content.decode()
        self.assertNotIn(reverse("admin:core_invoice_change", args=[self.inv.pk]), pal)

    def test_palette_has_see_all_link_and_new_groups(self):
        html = self.client.get(reverse("admin:search") + "?s=hayes").content.decode()
        self.assertIn(reverse("admin:core_invoice_change", args=[self.inv.pk]), html)
        self.assertIn(reverse("admin:core_estimate_change", args=[self.est.pk]), html)
        self.assertIn(reverse("search_page"), html)


class HeadsUpTests(MyDayBase):
    def setUp(self):
        super().setUp()
        Job.objects.filter(pk=self.job1.pk).update(heads_up="Call before arriving - dog")
        self.job1.refresh_from_db()
        self.v = self.visit(days=1)

    def test_schedule_and_pipeline_detail_and_tooltip(self):
        self.client.force_login(self.boss)
        d = self.client.get(reverse("schedule_entry_detail", args=[self.v.pk])).json()
        self.assertEqual(d["heads_up"], "Call before arriving - dog")
        p = self.client.get(reverse("pipeline_job_detail", args=[self.job1.pk])).json()
        self.assertEqual(p["heads_up"], "Call before arriving - dog")
        e = ScheduleEntry.objects.select_related("job__site").get(pk=self.v.pk)
        quiet = self.visit(job=self.job2, days=1)
        self.assertEqual(self.job2.heads_up, "")
        self.assertEqual(ScheduleEntry.objects.get(pk=quiet.pk).job.heads_up, "")

    def test_my_day_day_sheet_visit_list_customer_page_and_job_list_show_it(self):
        self.visit(days=0)
        self.client.force_login(self.al_user)
        self.assertIn("Call before arriving - dog", self.client.get(reverse("myday")).content.decode())
        self.assertEqual(myday.build_my_day(self.al).upcoming[0]["visits"][0]["heads_up"], "Call before arriving - dog")
        self.client.force_login(self.boss)
        day = timezone.localtime(self.v.starts_at).date()
        self.assertEqual(dsheet.build(day)["groups"][0]["visits"][0]["heads_up"], "Call before arriving - dog")
        self.assertIn("Call before arriving", self.client.get(reverse("day_sheet") + f"?date={day}").content.decode())
        self.assertIn("Call before arriving", self.client.get(reverse("visit_list")).content.decode())
        self.assertIn("Call before arriving", self.client.get(reverse("customer_page", args=[self.job1.primary_contact_id])).content.decode())
        self.assertIn("Call before arriving", self.client.get(reverse("admin:core_job_changelist")).content.decode())

    def test_job_form_has_the_field_first_and_it_is_escaped(self):
        self.client.force_login(self.boss)
        Job.objects.filter(pk=self.job1.pk).update(heads_up="<script>x</script>")
        html = self.client.get(reverse("admin:core_job_change", args=[self.job1.pk]) + "?edit=1").content.decode()
        self.assertIn('name="heads_up"', html)
        self.assertNotIn("<script>x</script>", self.client.get(reverse("visit_list")).content.decode())
        self.assertNotIn("<script>x</script>", self.client.get(reverse("admin:core_job_changelist")).content.decode())


class SavedFilterLogicTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.path = reverse("admin:core_job_changelist")
        self.other = get_user_model().objects.create_user("other", password="pw", is_staff=True)

    def test_clean_query(self):
        self.assertEqual(sfmod.clean_query("?stage__id__exact=3&p=2&page=4&q=roof+leak&csrfmiddlewaretoken=x&empty="), "stage__id__exact=3&q=roof+leak")
        for bad in ("", "?p=2", "?page=1&_popup=1", None, 5):
            with self.assertRaises(sfmod.SavedFilterError):
                sfmod.clean_query(bad)
        with self.assertRaises(sfmod.SavedFilterError):
            sfmod.clean_query("q=" + "a" * 1100)

    def test_save_validates_page_and_name_and_overwrites_same_name(self):
        f, created = sfmod.save(self.boss, self.path, "  Insurance   jobs ", "job_type=insurance")
        self.assertEqual((f.name, created), ("Insurance jobs", True))
        f2, created2 = sfmod.save(self.boss, self.path, "insurance jobs", "job_type=insurance&stage__id__exact=2", shared=True)
        self.assertEqual((f2.pk, created2, f2.shared), (f.pk, False, True))
        self.assertEqual(SavedFilter.objects.count(), 1)
        for args in ((self.path, "", "a=1"), (self.path, "x" * 61, "a=1"), ("/app/auth/user/", "ok", "a=1"), ("https://evil.example/", "ok", "a=1"), (self.path, "ok", "")):
            with self.subTest(args=args), self.assertRaises(sfmod.SavedFilterError):
                sfmod.save(self.boss, *args)

    def test_private_vs_shared_listing_and_delete_rights(self):
        mine = sfmod.save(self.boss, self.path, "Mine", "a=1")[0]
        shared = sfmod.save(self.boss, self.path, "Team view", "a=2", shared=True)[0]
        names = lambda u: [x["name"] for x in sfmod.listing(u, self.path)]      # noqa: E731
        self.assertEqual(names(self.boss), ["Mine", "Team view"])
        self.assertEqual(names(self.other), ["Team view"])                        # private ones stay private
        with self.assertRaises(sfmod.SavedFilterError):
            sfmod.delete(self.other, shared.pk)                                   # not theirs
        self.assertFalse(sfmod.listing(self.other, self.path)[0]["can_delete"])
        sfmod.delete(self.boss, mine.pk)
        with self.assertRaises(sfmod.SavedFilterError):
            sfmod.delete(self.boss, mine.pk)
        with self.assertRaises(sfmod.SavedFilterError):
            sfmod.delete(self.boss, True)
        self.assertEqual(sfmod.delete(self.boss, shared.pk).name, "Team view")

    def test_superuser_can_remove_anyones_and_per_user_cap(self):
        theirs = sfmod.save(self.other, self.path, "Theirs", "a=1", shared=True)[0]
        self.assertTrue(sfmod.listing(self.boss, self.path)[0]["can_delete"])
        sfmod.delete(self.boss, theirs.pk)
        for i in range(sfmod.PER_USER_MAX):
            sfmod.save(self.other, self.path, f"v{i}", f"a={i}")
        with self.assertRaises(sfmod.SavedFilterError):
            sfmod.save(self.other, self.path, "one too many", "a=1")
        sfmod.save(self.other, self.path, "v0", "a=999")                          # renaming an existing one is still fine


class SavedFilterPageTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.path = reverse("admin:core_job_changelist")

    def post(self, body):
        import json as _json
        return self.client.post(reverse("saved_filters"), _json.dumps(body), content_type="application/json")

    def test_api_save_list_delete(self):
        r = self.post({"action": "save", "path": self.path, "name": "Insurance", "query": "?job_type=insurance&p=3"}).json()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["filters"][0]["query"], "job_type=insurance")
        got = self.client.get(reverse("saved_filters") + f"?path={self.path}").json()
        self.assertEqual([f["name"] for f in got["filters"]], ["Insurance"])
        r = self.post({"action": "delete", "id": got["filters"][0]["id"]}).json()
        self.assertTrue(r["ok"] and r["filters"] == [])

    def test_api_errors(self):
        self.assertFalse(self.post({"action": "save", "path": self.path, "name": "", "query": "a=1"}).json()["ok"])
        self.assertFalse(self.post({"action": "save", "path": "/somewhere/else/", "name": "x", "query": "a=1"}).json()["ok"])
        self.assertFalse(self.post({"action": "zap"}).json()["ok"])
        self.assertFalse(self.client.get(reverse("saved_filters") + "?path=/nope/").json()["ok"])
        self.assertEqual(self.client.put(reverse("saved_filters")).status_code, 405)

    def test_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("saved_filters") + f"?path={self.path}").status_code, 302)

    def test_bar_appears_on_each_supported_page(self):
        pages = [reverse(n) for n in ("visit_list", "customer_directory", "pipeline_board", "unpaid_invoices", "profit_report",
                                      "admin:core_job_changelist", "admin:core_invoice_changelist", "admin:core_estimate_changelist",
                                      "admin:core_contact_changelist", "admin:core_property_changelist", "admin:core_timeentry_changelist", "admin:core_insuranceclaim_changelist",
                                      "admin:core_scheduleentry_changelist", "admin:core_prospect_changelist")]
        for url in pages + [reverse("schedule_board")]:
            with self.subTest(url=url):
                html = self.client.get(url).content.decode()
                self.assertIn('id="sf-root"', html)
                self.assertIn(reverse("saved_filters"), html)
        self.assertEqual(set(sfmod.allowed_paths()), set(pages) | {reverse("schedule_board")})
