"""Tests: hcp import."""
# ruff: noqa
from .common import (
    CUST_COLS,
    Contact,
    Crew,
    Employee,
    HcpBase,
    HcpImport,
    JOB_COLS,
    Job,
    Note,
    Property,
    ReviewRequest,
    ScheduleEntry,
    SimpleUploadedFile,
    StageDefinition,
    csv_text,
    cust,
    date,
    hcp,
    hjob,
    json,
    mock,
    override_settings,
    pl,
    profitmod,
    reverse,
    roles,
    stream,
    timedelta,
    timezone,
)


class HcpParseTests(HcpBase):
    def test_job_number_formula_wrapper_is_removed(self):
        self.assertEqual(hcp.job_number('="18-1"'), "18-1")
        self.assertEqual(hcp.job_number("49"), "49")
        self.assertEqual(hcp.job_number(' ="29000871-5" '), "29000871-5")

    def test_money_phone_and_address_helpers(self):
        self.assertEqual(hcp.cents("$1,987.96"), (198796, True))
        self.assertEqual(hcp.cents(""), (0, True))
        self.assertEqual(hcp.cents("abc"), (0, False))
        self.assertEqual(hcp.cents("NaN"), (0, False))
        self.assertEqual(hcp.phone("(501) 555-0101"), "501-555-0101")
        self.assertEqual(hcp.phone("15015550101"), "501-555-0101")
        self.assertEqual(hcp.split_address("2609 Shenandoah Valley Dr, Little Rock, AR 72212"), ("2609 Shenandoah Valley Dr", "Little Rock", "AR", "72212"))
        self.assertEqual(hcp.split_address("Apt 2, 5 Elm St, Conway, AR 72032")[0], "Apt 2, 5 Elm St")
        self.assertEqual(hcp.split_address("somewhere odd"), ("somewhere odd", "", "", ""))

    def test_names_flip_and_business_uses_company(self):
        self.assertEqual(hcp.person_name("", "", "Smith, Jo"), "Jo Smith")
        self.assertEqual(hcp.person_name("Jo", "Smith", "x"), "Jo Smith")
        self.assertEqual(hcp.person_name("Jo", "Smith", "x", "Acme Roofing", True), "Acme Roofing")
        self.assertEqual(hcp.drop_date_suffix("AB Jones 2018.12"), "AB Jones")

    def test_wrong_file_gets_a_clear_message(self):
        with self.assertRaises(hcp.ImportFileError) as e:
            hcp.parse_customers(stream(csv_text(JOB_COLS, [hjob(1, "x")])))
        self.assertIn("customer export", str(e.exception))
        with self.assertRaises(hcp.ImportFileError):
            hcp.parse_jobs(stream(csv_text(CUST_COLS, [cust("1", "A", "B")])))
        with self.assertRaises(hcp.ImportFileError):
            hcp.parse_jobs(stream(""))

    def test_blank_rows_are_ignored_and_control_characters_stripped(self):
        text = csv_text(JOB_COLS, [hjob(1, "Pat\x00 Hayes")]) + ",,,,,,,,,\n"
        jobs = hcp.parse_jobs(stream(text))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["customer"], "Pat Hayes")


class HcpPlanTests(HcpBase):
    def test_zero_dollar_finished_jobs_are_left_out_but_open_ones_stay(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [
            hjob(1, "Pat Hayes", amount="$0.00"), hjob(2, "Pat Hayes", amount="$500.00"),
            hjob(3, "Pat Hayes", status="Scheduled", amount="$0.00"), hjob(4, "Pat Hayes", status="Needs scheduling", amount="$0.00")])
        self.assertEqual([j["n"] for j in p["jobs"]], ["2", "3", "4"])
        self.assertEqual(p["counts"]["jobs_skipped_zero"], 1)
        self.assertEqual([j["s"] for j in p["jobs"]], ["paid", "scheduled", "contracted"])

    def test_finished_jobs_are_paid_with_dates_and_open_jobs_have_no_completed_date(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes"), hjob(2, "Pat Hayes", status="In progress")])
        done, live = p["jobs"]
        self.assertEqual((done["s"], done["dn"], done["cr"][:10], done["st"]), ("paid", "2021-03-03", "2021-03-02", ""))
        self.assertEqual((live["s"], live["dn"]), ("in_progress", ""))

    def test_job_matches_customer_by_name_in_any_order_and_adds_new_address(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Hayes, Pat"), hjob(2, "pat hayes", address="99 Elm St, Conway, AR 72032")])
        self.assertEqual(len(p["customers"]), 1)
        c = p["customers"][0]
        self.assertEqual([a["s"] for a in c["pr"]], ["12 Oak St", "99 Elm St"])
        self.assertEqual([j["p"] for j in p["jobs"]], [0, 1])

    def test_same_name_customers_are_split_by_street(self):
        p = self.plan([cust("1", "Pat", "Hayes"), cust("2", "Pat", "Hayes", **{"Address_1 Street Line 1": "5 Pine Dr"})],
                      [hjob(1, "Pat Hayes", address="5 Pine Dr, Little Rock, AR 72205")])
        self.assertEqual(p["jobs"][0]["c"], 1)
        self.assertEqual(p["problems"]["ambiguous"], 0)
        p = self.plan([cust("1", "Pat", "Hayes"), cust("2", "Pat", "Hayes", **{"Address_1 Street Line 1": "5 Pine Dr"})],
                      [hjob(1, "Pat Hayes", address="77 Nowhere Rd, Little Rock, AR 72205")])
        self.assertEqual(p["problems"]["ambiguous"], 1)

    def test_people_only_on_old_jobs_become_name_and_address_customers_once(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Old Timer 2018.12", address="1 Elm, Conway, AR 72032"),
                                                     hjob(2, "Old Timer 2018.12", address="1 Elm, Conway, AR 72032"),
                                                     hjob(3, "Old Timer 2018.12", address="2 Elm, Conway, AR 72032")])
        derived = [c for c in p["customers"] if c["derived"]]
        self.assertEqual(len(derived), 2)
        self.assertEqual(derived[0]["name"], "Old Timer")
        self.assertEqual((derived[0]["ph"], derived[0]["em"]), ("", ""))
        self.assertEqual(p["counts"]["customers_from_jobs"], 2)

    def test_street_alone_never_matches_a_different_person(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Someone Else", address="12 Oak St, Little Rock, AR 72205")])
        self.assertTrue(p["customers"][1]["derived"])

    def test_duplicate_job_numbers_each_get_their_own_id(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(49, "Pat Hayes"), hjob(49, "Pat Hayes", **{"Job created date": "2021-05-05T09:00:00-05:00"}),
                                                     hjob(49, "Pat Hayes", **{"Job created date": "2021-05-05T10:00:00-05:00"})])
        ids = [j["h"] for j in p["jobs"]]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(ids[0], "49")
        self.assertEqual(p["problems"]["duplicate_numbers"], ["49"])

    def test_commercial_and_repair_job_types(self):
        p = self.plan([cust("1", "Pat", "Hayes", Tags="'Arkansas- Commercial'"), cust("2", "Lee", "Park")],
                      [hjob(1, "Pat Hayes"), hjob(2, "Lee Park", **{"Job description": "Re-roof"}), hjob(3, "Lee Park", **{"Job description": "PMP 2020"})])
        self.assertEqual([j["t"] for j in p["jobs"]], ["commercial", "retail", "pmp"])

    def test_customer_cleanups_notifications_phone_email_and_unknown_status(self):
        p = self.plan([cust("1", "Pat", "Hayes", **{"Customer notifications enabled": "false", "Email": "not an email", "Mobile Number": "12345",
                                                      "Do Not Service": "true"})],
                      [hjob(1, "Pat Hayes", status="Archived")])
        c = p["customers"][0]
        self.assertTrue(c["oo"])
        self.assertEqual(c["em"], "")
        self.assertEqual((p["problems"]["bad_email"], p["problems"]["bad_phone"]), (1, 1))
        self.assertEqual(p["problems"]["unknown_status"], {"Archived": 1})
        self.assertEqual(p["jobs"], [])

    def test_a_job_without_an_address_uses_the_customers_first_address(self):
        p = self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes", address="")])
        self.assertEqual((p["jobs"][0]["p"], p["problems"]["no_address_job"]), (0, 1))

    def test_plan_is_json_safe(self):
        import json
        json.dumps(self.plan([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes"), hjob(2, "Nobody Known")]))


class HcpRunTests(HcpBase):
    def test_import_creates_customers_addresses_jobs_notes_and_keeps_dates(self):
        c = cust("100", "Pat", "Hayes", Email="pat@example.com", Notes="Gate code 1234", **{"Address_1 Notes": "Dog in back", "Lead Source": "Referral"})
        imp = self.run_import([c], [hjob(7, "Pat Hayes", amount="$1,987.96", due="$250.00")])
        self.assertEqual(imp.status, "done")
        self.assertEqual(imp.payload, {})
        contact = Contact.objects.get(hcp_id="100")
        self.assertEqual((contact.name, contact.phone, contact.email, contact.source, contact.preferred_contact), ("Pat Hayes", "501-555-0101", "pat@example.com", "Referral", "sms"))
        self.assertEqual(contact.created_at.year, 2021)
        prop = Property.objects.get(contact=contact)
        self.assertEqual((prop.address, prop.city, prop.state, prop.zip_code), ("12 Oak St", "Little Rock", "AR", "72205"))
        self.assertIn("Dog in back", prop.notes)
        self.assertIn("From Housecall Pro: Gate code 1234", prop.notes)
        job = Job.objects.get(hcp_id="7")
        self.assertEqual((job.contract_total_cents, job.stage.key, job.site, job.primary_contact), (198796, "paid", prop, contact))
        self.assertEqual((job.sold_at, job.completed_at, job.created_at.year), (date(2021, 3, 2), date(2021, 3, 3), 2021))
        self.assertEqual(job.job_number, "7")                  # the Housecall Pro number
        self.assertEqual(job.name, "Repair 2021.03.02")         # named like a new job, from the day it started
        note = job.notes.get()
        self.assertIn("job #7", note.body)
        self.assertIn("Balance due when imported: $250.00", note.body)
        self.assertEqual(imp.result["customers_created"], 1)

    def test_running_it_again_creates_nothing_new(self):
        customers, jobs = [cust("100", "Pat", "Hayes")], [hjob(7, "Pat Hayes"), hjob(8, "Old Name")]
        self.run_import(customers, jobs)
        counts = (Contact.objects.count(), Property.objects.count(), Job.objects.count(), Note.objects.count())
        imp = self.run_import(customers, jobs)
        self.assertEqual((Contact.objects.count(), Property.objects.count(), Job.objects.count(), Note.objects.count()), counts)
        self.assertEqual(imp.summary["customers_new"], 0)
        self.assertEqual(imp.summary["jobs_new"], 0)
        self.assertEqual(imp.result["jobs_existing"], 2)

    def test_existing_customer_with_same_mobile_is_linked_not_duplicated(self):
        mine = Contact.objects.create(name="Patricia H", phone="501-555-0101")
        imp = self.run_import([cust("100", "Pat", "Hayes")], [hjob(7, "Pat Hayes")])
        self.assertEqual(Contact.objects.filter(phone="501-555-0101").count(), 1)
        mine.refresh_from_db()
        self.assertEqual((mine.hcp_id, mine.name), ("100", "Patricia H"))
        self.assertEqual(Job.objects.get(hcp_id="7").primary_contact, mine)
        self.assertEqual(imp.result["customers_linked"], 1)
        self.assertEqual(imp.summary["customers_linked"], 1)

    def test_future_open_visits_go_on_the_schedule_with_matching_employees_only(self):
        Employee.objects.create(name="Miguel Diaz", role="laborer")
        future = (timezone.now() + timedelta(days=5)).replace(microsecond=0).isoformat()
        past = (timezone.now() - timedelta(days=5)).replace(microsecond=0).isoformat()
        imp = self.run_import([cust("100", "Pat", "Hayes")], [
            hjob(1, "Pat Hayes", status="Scheduled", **{"Job scheduled start date": future, "Assigned employees": "Miguel Diaz, Ghost Person"}),
            hjob(2, "Pat Hayes", status="Scheduled", **{"Job scheduled start date": past}),
            hjob(3, "Pat Hayes", status="Needs scheduling", **{"Job scheduled start date": ""})])
        self.assertEqual(ScheduleEntry.objects.count(), 1)
        v = ScheduleEntry.objects.get()
        self.assertEqual(v.job.hcp_id, "1")
        self.assertEqual(v.ends_at - v.starts_at, timedelta(hours=4))
        self.assertEqual(list(v.employees.values_list("name", flat=True)), ["Miguel Diaz"])
        self.assertEqual((imp.summary["visits"], imp.summary["past_open"]), (1, 1))
        self.assertEqual(imp.summary["unmatched_employees"], {"Ghost Person": 1})
        self.assertEqual(Job.objects.get(hcp_id="3").stage.key, "contracted")
        self.assertIsNone(Job.objects.get(hcp_id="1").completed_at)

    def test_opted_out_do_not_service_and_no_review_are_carried_over(self):
        today = timezone.localdate()
        recent = (timezone.now() - timedelta(days=10)).replace(microsecond=0).isoformat()
        self.run_import([cust("100", "Pat", "Hayes", Tags="'No Review'", **{"Customer notifications enabled": "false", "Do Not Service": "true"})],
                        [hjob(1, "Pat Hayes", **{"Job scheduled start date": recent})])
        self.assertTrue(Contact.objects.get(hcp_id="100").sms_opt_out)
        self.assertIn("DO NOT SERVICE", Property.objects.get().notes)
        self.assertEqual(ReviewRequest.objects.get().status, "skipped")

    def test_imported_jobs_stay_off_the_pipeline_and_out_of_profit(self):
        self.run_import([cust("100", "Pat", "Hayes")], [hjob(1, "Pat Hayes", status="Scheduled", amount="$900.00")])
        self.run_import([cust("101", "Lee", "Park", **{"Mobile Number": "5015550102", "Address_1 Street Line 1": "1 A St"})], [hjob(2, "Lee Park", address="1 A St, Little Rock, AR 72205")])
        done = Job.objects.get(hcp_id="2")
        board = pl.build_pipeline()
        on_board = [card.job.pk for col in board.columns for card in col.cards]
        self.assertIn(Job.objects.get(hcp_id="1").pk, on_board)            # the open job is there...
        self.assertNotIn(done.pk, on_board)                                 # ...finished history is not
        self.assertNotIn(done.pk, [r["job"].pk for r in profitmod.build({"period": "all"}, today=timezone.localdate())["rows"]])

    def test_failure_can_be_resumed_without_duplicates(self):
        imp = self.imp([cust("1", "A", "One", **{"Mobile Number": "5015550001", "Address_1 Street Line 1": "1 A"}),
                        cust("2", "B", "Two", **{"Mobile Number": "5015550002", "Address_1 Street Line 1": "2 B"})],
                       [hjob(1, "A One", address="1 A, X, AR 72205"), hjob(2, "B Two", address="2 B, X, AR 72205")])
        calls = {"n": 0}
        real = hcp._batch

        def flaky(rows, *a, **kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("boom")
            return real(rows, *a, **kw)

        with override_settings(HCP_IMPORT_SYNC=True):
            hcp.HcpImport.objects.filter(pk=imp.pk).update(total_steps=2)
            old = hcp.BATCH
            try:
                hcp._batch = flaky
                hcp.run(imp.pk, batch=1)
            finally:
                hcp._batch = real
            imp.refresh_from_db()
            self.assertEqual(imp.status, "failed")
            self.assertIn("boom", imp.message)
            self.assertEqual(Contact.objects.exclude(hcp_id="").count(), 1)
            self.assertEqual(hcp.start(imp.pk), "")
        imp.refresh_from_db()
        self.assertEqual(imp.status, "done")
        self.assertEqual((Contact.objects.exclude(hcp_id="").count(), Job.objects.exclude(hcp_id="").count()), (2, 2))

    def test_plan_is_stored_compressed_and_round_trips(self):
        imp = self.imp([cust("1", "A", "One")], [hjob(1, "A One")])
        self.assertEqual(list(imp.payload), ["gz"])
        plan = hcp.unpack(imp.payload)
        self.assertEqual((plan["customers"][0]["name"], plan["jobs"][0]["h"]), ("A One", "1"))
        self.assertEqual(hcp.unpack({"customers": []}), {"customers": []})          # older, uncompressed plans still work

    def test_a_dropped_database_connection_is_retried_without_double_counting(self):
        from django.db import OperationalError
        imp = self.imp([cust("1", "A", "One")], [hjob(1, "A One")])
        real, calls = hcp._batch, {"n": 0}

        def flaky(rows, customers, by_customer, stages, employees, linked, now, totals):
            calls["n"] += 1
            if calls["n"] == 1:
                totals["jobs_created"] += 99
                raise OperationalError("SSL error: unexpected eof while reading")
            return real(rows, customers, by_customer, stages, employees, linked, now, totals)

        from unittest import mock
        with override_settings(HCP_IMPORT_SYNC=True), mock.patch.object(hcp, "_batch", flaky), mock.patch.object(hcp.time, "sleep"):
            self.assertEqual(hcp.start(imp.pk), "")
        imp.refresh_from_db()
        self.assertEqual((imp.status, calls["n"], imp.result["jobs_created"]), ("done", 2, 1))

    def test_missing_stage_blocks_the_start(self):
        StageDefinition.objects.filter(key="in_progress").delete()
        imp = self.imp([cust("1", "A", "One")], [hjob(1, "A One", status="In progress")])
        self.assertIn("in_progress", imp.summary["missing_stages"])
        self.assertIn("stages are missing", hcp.start(imp.pk))
        imp.refresh_from_db()
        self.assertEqual(imp.status, "preview")

    def test_discard_deletes_the_uploaded_data(self):
        imp = self.imp([cust("1", "A", "One")], [hjob(1, "A One")])
        hcp.discard(imp.pk)
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.payload), ("discarded", {}))
        self.assertEqual(Contact.objects.exclude(hcp_id="").count(), 0)

    def test_only_one_import_runs_at_a_time(self):
        a = self.imp([cust("1", "A", "One")], [hjob(1, "A One")])
        b = self.imp([cust("2", "B", "Two")], [hjob(2, "B Two")])
        HcpImport.objects.filter(pk=a.pk).update(status="running", heartbeat=timezone.now())
        self.assertIn("still running", hcp.start(b.pk))
        HcpImport.objects.filter(pk=a.pk).update(heartbeat=timezone.now() - timedelta(minutes=10))
        with override_settings(HCP_IMPORT_SYNC=True):
            self.assertEqual(hcp.start(b.pk), "")

    def test_very_long_values_are_trimmed_not_crashing(self):
        long = "x" * 500
        self.run_import([cust("1", long, "Z", **{"Address_1 Street Line 1": long, "Address_1 City": long, "Lead Source": long})],
                        [hjob(1, f"{long} Z", address=f"{long}, {long}, AR 72205")])
        self.assertEqual(Contact.objects.exclude(hcp_id="").count(), 1)
        self.assertLessEqual(len(Property.objects.get().address), 200)


class HcpPageTests(HcpBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("hcp_import")

    def upload(self, customers, jobs, **kw):
        return self.client.post(self.url, {
            "customers": SimpleUploadedFile("c.csv", csv_text(CUST_COLS, customers).encode("utf-8-sig"), content_type="text/csv"),
            "jobs": SimpleUploadedFile("j.csv", csv_text(JOB_COLS, jobs).encode("utf-8"), content_type="text/csv")}, **kw)

    def test_upload_leads_to_a_review_page_that_creates_nothing(self):
        r = self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes"), hjob(2, "Pat Hayes", amount="$0.00")])
        imp = HcpImport.objects.get()
        self.assertRedirects(r, reverse("hcp_review", args=[imp.pk]), fetch_redirect_response=False)
        html = self.client.get(reverse("hcp_review", args=[imp.pk])).content.decode()
        self.assertIn("Nothing has been created yet", html)
        self.assertIn("Import everything above", html)
        self.assertEqual(Contact.objects.exclude(hcp_id="").count(), 0)

    def test_wrong_files_are_explained_not_crashed(self):
        r = self.client.post(self.url, {"customers": SimpleUploadedFile("c.csv", csv_text(JOB_COLS, [hjob(1, "x")]).encode()),
                                         "jobs": SimpleUploadedFile("j.csv", csv_text(JOB_COLS, [hjob(1, "x")]).encode())}, follow=True)
        self.assertIn("doesn&#x27;t look like the customer export", r.content.decode())
        r = self.client.post(self.url, {}, follow=True)
        self.assertIn("Choose both files", r.content.decode())
        r = self.client.post(self.url, {"customers": SimpleUploadedFile("c.csv", b"\xff\xfe\x00bad"), "jobs": SimpleUploadedFile("j.csv", b"\xff\xfe")}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(HcpImport.objects.count(), 0)

    def test_an_unexpected_failure_shows_a_message_not_a_server_error(self):
        from unittest import mock
        with mock.patch.object(hcp, "build_import", side_effect=RuntimeError("disk full")), self.assertLogs("core.hcp_views", "ERROR"):
            r = self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes")], follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Something went wrong while reading the files (RuntimeError: disk full)", r.content.decode())
        self.assertEqual(HcpImport.objects.count(), 0)

    def test_start_and_status_and_done_page(self):
        self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes")])
        imp = HcpImport.objects.get()
        with override_settings(HCP_IMPORT_SYNC=True):
            self.client.post(reverse("hcp_act", args=[imp.pk]), {"action": "start"})
        data = self.client.get(reverse("hcp_status", args=[imp.pk])).json()
        self.assertEqual((data["status"], data["done"], data["total"]), ("done", 1, 1))
        html = self.client.get(reverse("hcp_review", args=[imp.pk])).content.decode()
        self.assertIn("Finished", html)
        self.assertIn("New customers", html)

    def test_discard_through_the_page(self):
        self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes")])
        imp = HcpImport.objects.get()
        r = self.client.post(reverse("hcp_act", args=[imp.pk]), {"action": "discard"})
        self.assertRedirects(r, self.url, fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("hcp_review", args=[imp.pk])).status_code, 404)

    def test_only_the_owner_can_use_it(self):
        self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes")])
        imp = HcpImport.objects.get()
        self.limited_user("view_job", "add_job", "add_contact")          # cannot delete jobs, so not an owner-level login
        for url in (self.url, reverse("hcp_review", args=[imp.pk]), reverse("hcp_status", args=[imp.pk])):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(reverse("hcp_act", args=[imp.pk]), {"action": "start"}).status_code, 403)
        self.assertEqual(self.client.post(self.url, {}).status_code, 403)

    def test_get_on_the_action_url_is_refused_and_anonymous_redirects(self):
        self.upload([cust("1", "Pat", "Hayes")], [hjob(1, "Pat Hayes")])
        imp = HcpImport.objects.get()
        self.assertEqual(self.client.get(reverse("hcp_act", args=[imp.pk])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_sidebar_entry_is_owner_only(self):
        self.assertIn(self.url, self.client.get(reverse("admin:index")).content.decode())
        from .. import roles
        self.assertTrue(roles.may_hcp_import(self.boss))
        for role in ("sales", "pm", "dispatcher"):
            self.assertNotIn(("core", "delete_job"), roles.codenames(role))


class HcpPeopleTests(HcpBase):
    def jobs_csv(self, rows):
        return csv_text(JOB_COLS, rows)

    def future(self, days=5):
        return (timezone.now() + timedelta(days=days)).replace(microsecond=0).isoformat()

    def imported_visit(self, employees="Miguel Diaz, Cody Davis", num=1):
        """Import one open job with a future visit, with nobody in the CRM yet."""
        rows = [hjob(num, "Pat Hayes", status="Scheduled", **{"Job scheduled start date": self.future(), "Assigned employees": employees})]
        self.run_import([cust("100", "Pat", "Hayes")], rows)
        return rows

    def test_names_are_counted_and_old_ones_are_unticked_by_default(self):
        old = hjob(1, "Pat Hayes", **{"Assigned employees": "Retired Rick", "Job scheduled start date": "2021-03-03T08:00:00-06:00"})
        new = hjob(2, "Pat Hayes", **{"Assigned employees": "Miguel Diaz, Cody Davis", "Job scheduled start date": (timezone.now() - timedelta(days=10)).isoformat()})
        new2 = hjob(3, "Pat Hayes", **{"Assigned employees": "Miguel Diaz", "Job scheduled start date": (timezone.now() - timedelta(days=20)).isoformat()})
        plan = hcp.plan_people(hcp.parse_jobs(stream(self.jobs_csv([old, new, new2]))))
        by = {n["n"]: n for n in plan["names"]}
        self.assertEqual([n["n"] for n in plan["names"]][0], "Miguel Diaz")
        self.assertEqual((by["Miguel Diaz"]["jobs"], by["Miguel Diaz"]["recent"], by["Retired Rick"]["recent"]), (2, True, False))

    def test_adds_chosen_people_and_fills_only_empty_future_visits(self):
        self.imported_visit()
        self.assertEqual(ScheduleEntry.objects.get().employees.count(), 0)
        imp = hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz, Cody Davis"})])))
        self.assertEqual((imp.summary["visits_waiting"], imp.summary["visits_in_file"]), (1, 1))
        result = hcp.apply_people(imp.pk, {"Miguel Diaz": "crew_lead", "Cody Davis": "laborer"})
        self.assertEqual((result["people_added"], result["visits_filled"]), (2, 1))
        self.assertEqual(Employee.objects.get(name="Miguel Diaz").role, "crew_lead")
        self.assertEqual(sorted(ScheduleEntry.objects.get().employees.values_list("name", flat=True)), ["Cody Davis", "Miguel Diaz"])
        imp.refresh_from_db()
        self.assertEqual((imp.status, imp.payload), ("done", {}))

    def test_unticked_people_are_not_added_and_existing_ones_not_duplicated(self):
        Employee.objects.create(name="miguel diaz", role="owner")
        self.imported_visit()
        imp = hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz, Cody Davis"})])))
        self.assertEqual({n["n"]: n["exists"] for n in imp.summary["names"]}, {"Miguel Diaz": True, "Cody Davis": False})
        result = hcp.apply_people(imp.pk, {"Miguel Diaz": "laborer"})
        self.assertEqual((result["people_added"], result["people_existing"]), (0, 1))
        self.assertEqual(Employee.objects.filter(name__iexact="miguel diaz").count(), 1)
        self.assertFalse(Employee.objects.filter(name="Cody Davis").exists())
        self.assertEqual(list(ScheduleEntry.objects.get().employees.values_list("name", flat=True)), ["miguel diaz"])

    def test_visits_that_already_have_people_or_a_crew_are_left_alone(self):
        self.imported_visit()
        v = ScheduleEntry.objects.get()
        v.assigned_crew = Crew.objects.create(name="Crew A")
        v.save()
        imp = hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz"})])))
        self.assertEqual(imp.summary["visits_waiting"], 0)
        self.assertEqual(hcp.apply_people(imp.pk, {"Miguel Diaz": "laborer"})["visits_filled"], 0)

    def test_duplicate_job_numbers_still_find_the_right_visit(self):
        rows = [hjob(7, "Pat Hayes", status="Scheduled", **{"Job scheduled start date": self.future(3), "Assigned employees": "Ann One"}),
                hjob(7, "Pat Hayes", status="Scheduled", **{"Job scheduled start date": self.future(4), "Assigned employees": "Bob Two",
                                                            "Job created date": "2021-05-05T09:00:00-05:00"})]
        self.run_import([cust("100", "Pat", "Hayes")], rows)
        imp = hcp.build_people(self.boss, stream(self.jobs_csv(rows)))
        hcp.apply_people(imp.pk, {"Ann One": "laborer", "Bob Two": "laborer"})
        got = {e.job.hcp_id: list(e.employees.values_list("name", flat=True)) for e in ScheduleEntry.objects.select_related("job")}
        self.assertEqual(sorted(got.values()), [["Ann One"], ["Bob Two"]])

    def test_a_bad_role_or_reused_upload_is_refused(self):
        self.imported_visit()
        imp = hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz"})])))
        with self.assertRaises(hcp.ImportFileError):
            hcp.apply_people(imp.pk, {"Miguel Diaz": "emperor"})
        self.assertFalse(Employee.objects.filter(name="Miguel Diaz").exists())
        hcp.apply_people(imp.pk, {"Miguel Diaz": "laborer"})
        with self.assertRaises(hcp.ImportFileError):
            hcp.apply_people(imp.pk, {"Miguel Diaz": "laborer"})

    def test_file_without_employee_names_is_explained(self):
        with self.assertRaises(hcp.ImportFileError):
            hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes")])))

    def test_pages_end_to_end(self):
        self.imported_visit()
        url = reverse("hcp_people")
        self.assertEqual(self.client.get(url).status_code, 200)
        r = self.client.post(url, {"jobs": SimpleUploadedFile("j.csv", self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz, Cody Davis"})]).encode())})
        imp = HcpImport.objects.latest("pk")
        self.assertRedirects(r, reverse("hcp_people_review", args=[imp.pk]), fetch_redirect_response=False)
        html = self.client.get(reverse("hcp_people_review", args=[imp.pk])).content.decode()
        self.assertIn("Miguel Diaz", html)
        self.assertIn("Nothing has been changed yet", html)
        self.client.post(reverse("hcp_people_review", args=[imp.pk]), {"add_0": "on", "role_0": "crew_lead", "add_1": "on", "role_1": "laborer", "action": "apply"})
        self.assertEqual(Employee.objects.filter(name__in=["Miguel Diaz", "Cody Davis"]).count(), 2)
        self.assertIn("Employees added", self.client.get(reverse("hcp_people_review", args=[imp.pk])).content.decode())
        self.assertEqual(self.client.post(reverse("hcp_people_review", args=[imp.pk]), {"add_0": "on", "action": "apply"}, follow=True).status_code, 200)
        self.assertEqual(Employee.objects.filter(name__in=["Miguel Diaz", "Cody Davis"]).count(), 2)

    def test_wrong_file_and_permissions(self):
        r = self.client.post(reverse("hcp_people"), {"jobs": SimpleUploadedFile("c.csv", csv_text(CUST_COLS, [cust("1", "A", "B")]).encode())}, follow=True)
        self.assertIn("job export", r.content.decode())
        self.limited_user("view_job", "add_job", "add_contact")
        self.assertEqual(self.client.get(reverse("hcp_people")).status_code, 403)

    def test_main_import_pages_do_not_mix_up_with_people_uploads(self):
        self.imported_visit()
        imp = hcp.build_people(self.boss, stream(self.jobs_csv([hjob(1, "Pat Hayes", status="Scheduled", **{
            "Job scheduled start date": self.future(), "Assigned employees": "Miguel Diaz"})])))
        self.assertRedirects(self.client.get(reverse("hcp_review", args=[imp.pk])), reverse("hcp_people_review", args=[imp.pk]), fetch_redirect_response=False)
        self.assertIn("adding people", hcp.start(imp.pk))


class HcpSegmentImportTests(HcpBase):
    CUSTS = [cust("c1", "Pat", "Hayes")]

    def segs(self, *rows):
        return [hjob(n, "Pat Hayes", status=st, amount=a, **kw) for n, st, a, kw in rows]

    def test_family_becomes_one_job_with_days(self):
        plan = self.plan(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {}), ("1800-2", "Completed", "$0.00", {}), ("1800-3", "Completed", "$0.00", {})))
        self.assertEqual(len(plan["jobs"]), 1)
        job = plan["jobs"][0]
        self.assertEqual((job["n"], job["a"], len(job["days"])), ("1800-1", 500000, 3))
        self.assertEqual((plan["counts"]["segment_jobs"], plan["counts"]["segment_days"]), (1, 3))

    def test_not_a_family_when_customer_differs_or_alone(self):
        custs = self.CUSTS + [cust("c2", "Lee", "Moss")]
        jobs = [hjob("1800-1", "Pat Hayes"), hjob("1800-2", "Lee Moss", address="9 Elm St, Little Rock, AR 72205"), hjob("55-1", "Pat Hayes")]
        plan = self.plan(custs, jobs)
        self.assertEqual(len(plan["jobs"]), 3)
        self.assertFalse(any(j.get("days") for j in plan["jobs"]))

    def test_amounts_add_up_and_zero_dollar_family_is_skipped(self):
        plan = self.plan(self.CUSTS, self.segs(("2000-1", "Completed", "$100.00", {}), ("2000-2", "Completed", "$0.00", {}), ("2000-3", "Completed", "$100.00", {})))
        self.assertEqual((len(plan["jobs"]), plan["jobs"][0]["a"], len(plan["jobs"][0]["days"])), (1, 10000, 3))
        plan = self.plan(self.CUSTS, self.segs(("2100-1", "Completed", "$0.00", {}), ("2100-2", "Completed", "$0.00", {})))
        self.assertEqual(plan["jobs"], [])

    def test_repeated_amount_is_counted_once_and_old_double_is_fixed(self):
        plan = self.plan(self.CUSTS, self.segs(("2200-1", "Completed", "$4800.00", {}), ("2200-2", "Completed", "$4800.00", {})))
        self.assertEqual(plan["jobs"][0]["a"], 480000)
        self.run_import(self.CUSTS, self.segs(("2200-1", "Completed", "$4800.00", {})))
        job = Job.objects.get(hcp_id="2200-1")
        Job.objects.filter(pk=job.pk).update(contract_total_cents=960000)   # the old double count
        files = self.segs(("2200-1", "Completed", "$4800.00", {}), ("2200-2", "Completed", "$4800.00", {}))
        imp = self.run_import(self.CUSTS, files)
        job.refresh_from_db()
        self.assertEqual(job.contract_total_cents, 480000)
        self.assertEqual(imp.result["totals_fixed"], 1)
        Job.objects.filter(pk=job.pk).update(contract_total_cents=777700)   # edited by hand: left alone, but offered for review
        imp = self.run_import(self.CUSTS, files)
        job.refresh_from_db()
        self.assertEqual(job.contract_total_cents, 777700)
        row = imp.result["review"][0]
        self.assertEqual((row["pk"], row["now"], row["hcp"]), (job.pk, 777700, 480000))
        self.client.force_login(self.boss)
        r = self.client.post(reverse("hcp_fix_totals", args=[imp.pk]), {"job": [str(job.pk)]})
        self.assertEqual(r.status_code, 302)
        job.refresh_from_db()
        self.assertEqual(job.contract_total_cents, 480000)
        r = self.client.get(reverse("hcp_review", args=[imp.pk]))
        self.assertContains(r, "Job totals that differ")

    def test_segment_with_its_own_price_stays_a_separate_job(self):
        plan = self.plan(self.CUSTS, self.segs(("235365-1", "Completed", "$4800.00", {}), ("235365-2", "Completed", "$179.00", {}),
                                               ("235365-3", "Completed", "$179.00", {}), ("235365-4", "Completed", "$0.00", {})))
        by = {j["n"]: j for j in plan["jobs"]}
        self.assertEqual(sorted(by), ["235365-1", "235365-2", "235365-3"])
        self.assertEqual((by["235365-1"]["a"], len(by["235365-1"]["days"])), (480000, 2))     # the job plus its $0 day
        self.assertNotIn("days", by["235365-2"])
        self.assertEqual(by["235365-3"]["a"], 17900)

    def test_open_segment_makes_the_job_open(self):
        future = (timezone.now() + timedelta(days=3)).strftime("%Y-%m-%dT08:00:00-05:00")
        plan = self.plan(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {}), ("1800-2", "Scheduled", "$0.00", {"Job scheduled start date": future})))
        job = plan["jobs"][0]
        self.assertEqual(job["s"], "scheduled")
        self.assertTrue(any(d["o"] for d in job["days"]))

    def test_import_creates_days_and_notes_on_them(self):
        imp = self.run_import(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {}), ("1800-2", "Completed", "$0.00", {"Job description": "Day two, tear off"}),
                                                    ("1800-3", "Completed", "$0.00", {})))
        job = Job.objects.get(hcp_id="1800-1")
        self.assertEqual(Job.objects.count(), 1)
        self.assertEqual(job.contract_total_cents, 500000)
        days = list(job.schedule_entries.order_by("starts_at", "hcp_ref"))
        self.assertEqual(sorted(d.hcp_ref for d in days), ["1800-1", "1800-2", "1800-3"])
        self.assertTrue(all(d.status == "done" for d in days))
        note = job.notes.get(body__contains="1800-2")
        self.assertEqual(note.visit.hcp_ref, "1800-2")
        self.assertEqual(job.notes.get(body__startswith="Imported").visit.hcp_ref, "1800-1")
        self.assertEqual(imp.result["visits_created"], 3)

    def test_reimport_adds_missing_days_to_an_existing_job_once(self):
        self.run_import(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {})))
        job = Job.objects.get(hcp_id="1800-1")
        self.assertEqual(job.schedule_entries.count(), 0)
        files = self.segs(("1800-1", "Completed", "$5000.00", {}), ("1800-2", "Completed", "$0.00", {}), ("1800-3", "Completed", "$0.00", {}))
        imp = self.run_import(self.CUSTS, files)
        self.assertEqual(job.schedule_entries.count(), 3)
        self.assertEqual(imp.result["days_added"], 3)
        self.run_import(self.CUSTS, files)
        self.assertEqual(job.schedule_entries.count(), 3)
        self.assertEqual(Job.objects.count(), 1)

    def test_segment_that_is_still_its_own_job_waits_for_the_merge(self):
        self.run_import(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {})))
        other = Job.objects.get(hcp_id="1800-1")
        Job.objects.create(site=other.site, primary_contact=other.primary_contact, stage=other.stage, hcp_id="1800-2", contract_total_cents=0)
        imp = self.run_import(self.CUSTS, self.segs(("1800-1", "Completed", "$5000.00", {}), ("1800-2", "Completed", "$0.00", {}), ("1800-3", "Completed", "$0.00", {})))
        refs = sorted(other.schedule_entries.values_list("hcp_ref", flat=True))
        self.assertEqual(refs, ["1800-1", "1800-3"])
        self.assertEqual(imp.result["days_waiting_for_merge"], 1)
