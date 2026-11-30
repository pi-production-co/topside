"""Tests: job numbers merge."""
# ruff: noqa
from .common import (
    BrandSettings,
    Contact,
    DashboardBase,
    Employee,
    Estimate,
    HcpBase,
    Invoice,
    Job,
    JobFile,
    Note,
    Permission,
    PipelineTestBase,
    Property,
    ScheduleEntry,
    StageDefinition,
    TestCase,
    TimeEntry,
    cust,
    get_user_model,
    hjob,
    jm,
    reverse,
    timedelta,
    timezone,
)


class SegmentNumberTests(TestCase):
    def test_split_number(self):
        self.assertEqual(jm.split_number("1800-2"), ("1800", 2))
        self.assertEqual(jm.split_number("29000871-5"), ("29000871", 5))
        self.assertIsNone(jm.split_number("1800"))
        self.assertIsNone(jm.split_number("J00012"))
        self.assertEqual(jm.split_number("18-1~20210302"[:4]), ("18", 1))


class JobMergeTests(PipelineTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.contact = Contact.objects.create(name="Pat Hayes")
        self.site = Property.objects.create(contact=self.contact, address="12 Oak St", city="Little Rock")
        self.emp = Employee.objects.create(name="Cody", role="laborer")

    def seg(self, number, stage="paid", total=0, **kw):
        j = Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.s[stage], hcp_id=number, contract_total_cents=total, **kw)
        Note.objects.create(job=j, body=f"Imported from Housecall Pro job #{number}")
        return j

    def test_find_groups_by_base_customer_and_site(self):
        self.seg("1800-1"); self.seg("1800-2"); self.seg("1900-1")
        other = Contact.objects.create(name="Lee Moss")
        site2 = Property.objects.create(contact=other, address="3 Elm", city="LR")
        Job.objects.create(site=site2, primary_contact=other, stage=self.s["paid"], hcp_id="1800-3")
        groups = jm.find()
        self.assertEqual(len(groups), 1)
        self.assertEqual((groups[0]["base"], [m["number"] for m in groups[0]["members"]]), ("1800", ["1800-1", "1800-2"]))

    def test_merge_counts_a_repeated_amount_once(self):
        parent, child = self.seg("235365-1", total=480000), self.seg("235365-2", total=480000)
        g = jm.find()[0]
        self.assertTrue(g["repeated"])
        self.assertEqual(g["total_dollars"], "4,800.00")
        jm.merge(parent.pk, [child.pk])
        parent.refresh_from_db()
        self.assertEqual(parent.contract_total_cents, 480000)
        self.assertEqual(jm.counted([500, 0, 300, 0]), (800, False))
        self.assertEqual(jm.counted([480000, 480000, 17900, 17900, 17900, 17900]), (551600, True))   # repeat jobs of the same price are real

    def test_find_leaves_out_segments_with_their_own_price(self):
        self.seg("9-1", total=480000); self.seg("9-2", total=0); self.seg("9-3", total=17900); self.seg("9-4", total=17900); self.seg("9-5", total=480000)
        g = jm.find()[0]
        self.assertEqual([m["number"] for m in g["members"]], ["9-1", "9-2", "9-5"])
        self.assertEqual([x["number"] for x in g["separate"]], ["9-3", "9-4"])
        self.assertEqual(g["total_dollars"], "4,800.00")
        jm.merge(g["parent"].pk, [j.pk for j in g["children"]])
        self.assertEqual(sorted(Job.objects.values_list("hcp_id", flat=True)), ["9-1", "9-3", "9-4"])
        self.assertEqual(jm.find(), [])
        self.assertFalse(jm.stays_separate(0, 500))

    def test_suffix_order_is_numeric(self):
        for n in ("5-1", "5-2", "5-10"):
            self.seg(n)
        self.assertEqual([m["number"] for m in jm.find()[0]["members"]], ["5-1", "5-2", "5-10"])

    def test_merge_moves_everything_under_days(self):
        parent, c2, c3 = self.seg("1800-1", total=500000), self.seg("1800-2"), self.seg("1800-3")
        t = timezone.now() - timedelta(days=5)
        TimeEntry.objects.create(employee=self.emp, job=c2, clock_in=t, clock_out=t + timedelta(hours=8))
        JobFile.objects.create(job=c3, file="job_files/x.jpg", kind="photo")
        inv = Invoice.objects.create(job=c3, status="sent")
        r = jm.merge(parent.pk, [c2.pk, c3.pk])
        self.assertEqual((r["merged"], r["kept"]), (2, []))
        self.assertEqual(list(Job.objects.values_list("hcp_id", flat=True)), ["1800-1"])
        parent.refresh_from_db()
        self.assertEqual(parent.contract_total_cents, 500000)
        days = {d.hcp_ref: d for d in parent.schedule_entries.all()}
        self.assertEqual(sorted(days), ["1800-1", "1800-2", "1800-3"])
        self.assertEqual(TimeEntry.objects.get().schedule_entry, days["1800-2"])
        self.assertEqual(JobFile.objects.get().visit, days["1800-3"])
        self.assertEqual(Note.objects.get(body__contains="#1800-3").visit, days["1800-3"])
        self.assertEqual(Note.objects.get(body__contains="#1800-3").job, parent)
        inv.refresh_from_db()
        self.assertEqual(inv.job, parent)
        self.assertTrue(parent.notes.filter(body__startswith="Merged Housecall Pro segments").exists())

    def test_existing_visits_become_the_days(self):
        parent, c2 = self.seg("7-1"), self.seg("7-2")
        t = timezone.now() + timedelta(days=2)
        v = ScheduleEntry.objects.create(job=c2, kind="install", starts_at=t, ends_at=t + timedelta(hours=4))
        jm.merge(parent.pk, [c2.pk])
        v.refresh_from_db()
        self.assertEqual((v.job, v.hcp_ref), (parent, "7-2"))
        self.assertEqual(parent.schedule_entries.count(), 2)          # the real visit plus the day made for the parent

    def test_open_segment_reopens_a_finished_job(self):
        parent, c2 = self.seg("8-1", stage="paid"), self.seg("8-2", stage="scheduled")
        jm.merge(parent.pk, [c2.pk])
        parent.refresh_from_db()
        self.assertEqual(parent.stage.key, "scheduled")
        self.assertIsNone(parent.completed_at)

    def test_amounts_add(self):
        parent, c2 = self.seg("9-1", total=1000), self.seg("9-2", total=250)
        jm.merge(parent.pk, [c2.pk])
        parent.refresh_from_db()
        self.assertEqual(parent.contract_total_cents, 1250)

    def test_segment_with_something_that_cannot_move_is_kept(self):
        parent, c2 = self.seg("6-1"), self.seg("6-2")
        Estimate.objects.create(job=parent, version=1, tier="single")
        Estimate.objects.create(job=c2, version=1, tier="single")
        r = jm.merge(parent.pk, [c2.pk])
        self.assertEqual((r["merged"], r["kept"]), (0, ["6-2"]))
        self.assertTrue(Job.objects.filter(hcp_id="6-2").exists())
        self.assertEqual(Estimate.objects.filter(job=c2).count(), 1)

    def test_merge_all_and_idempotent(self):
        for n in ("1-1", "1-2", "2-1", "2-2", "2-3"):
            self.seg(n)
        r = jm.merge_all()
        self.assertEqual((r["families"], r["merged"]), (2, 3))
        self.assertEqual(jm.merge_all()["families"], 0)

    def test_page(self):
        self.seg("1800-1"); self.seg("1800-2")
        r = self.client.get(reverse("merge_jobs"))
        self.assertContains(r, "1800-2")
        p = jm.find()[0]["parent"].pk
        r = self.client.post(reverse("merge_jobs"), {"family": [str(p)]}, follow=True)
        self.assertContains(r, "now hold 2 days")
        self.assertEqual(Job.objects.count(), 1)
        self.assertContains(self.client.post(reverse("merge_jobs"), {}, follow=True), "nothing changed")
        self.assertContains(self.client.get(reverse("merge_jobs")), "No families")

    def test_page_owner_only(self):
        u = get_user_model().objects.create_user("nope", password="pw", is_staff=True)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("merge_jobs")).status_code, 403)
        self.assertEqual(self.client.post(reverse("merge_jobs"), {}).status_code, 403)


class JobNumberTests(HcpBase):
    CUSTS = [cust("c1", "Pat", "Hayes")]

    def test_new_import_uses_the_hcp_number_and_keeps_old_j_number_searchable(self):
        self.run_import(self.CUSTS, [hjob("235365", "Pat Hayes")])
        job = Job.objects.get()
        self.assertEqual(job.job_number, "235365")
        from core import search
        self.assertTrue(search.search(f"J{job.pk:05d}")["jobs"])

    def test_repeated_hcp_number_keeps_a_j_number_for_the_later_job(self):
        from core import job_numbers as jn
        taken = set()
        self.assertEqual(jn.pick("1800-1", taken), "1800-1")
        self.assertEqual(jn.pick("1800-1~2025-01-02", taken), "")
        self.assertEqual(jn.pick("x" * 30, taken), "")
        self.assertEqual(jn.pick("", taken), "")

    def test_page_switches_existing_jobs_once(self):
        contact = Contact.objects.create(name="Pat Hayes")
        site = Property.objects.create(contact=contact, address="12 Oak St", city="LR")
        stage = StageDefinition.objects.first()
        a = Job.objects.create(site=site, primary_contact=contact, stage=stage, hcp_id="500")
        b = Job.objects.create(site=site, primary_contact=contact, stage=stage, hcp_id="500~2025-02-03")
        c = Job.objects.create(site=site, primary_contact=contact, stage=stage)
        self.assertTrue(a.job_number.startswith("J"))
        self.assertContains(self.client.get(reverse("job_numbers")), "1</b> job")
        r = self.client.post(reverse("job_numbers"))
        self.assertEqual(r.status_code, 302)
        for j in (a, b, c):
            j.refresh_from_db()
        self.assertEqual((a.job_number, b.job_number[0], c.job_number[0]), ("500", "J", "J"))
        self.assertContains(self.client.get(reverse("job_numbers")), "already shows")


class NextJobNumberTests(HcpBase):
    def setUp(self):
        super().setUp()
        self.contact = Contact.objects.create(name="Pat Hayes")
        self.site = Property.objects.create(contact=self.contact, address="12 Oak St", city="LR")
        self.stage = StageDefinition.objects.first()

    def make(self):
        return Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage)

    def test_without_a_counter_new_jobs_get_j_numbers(self):
        self.assertTrue(self.make().job_number.startswith("J"))

    def test_counter_counts_up_and_skips_taken_numbers(self):
        from core import job_numbers as jn
        Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage, hcp_id="29000002", job_number="29000002")
        jn.set_next(29000001)
        self.assertEqual([self.make().job_number for _ in range(3)], ["29000001", "29000003", "29000004"])
        self.assertEqual(BrandSettings.objects.get(pk=1).next_job_number, 29000005)
        jn.set_next("")
        self.assertTrue(self.make().job_number.startswith("J"))

    def test_page_saves_the_counter_and_suggests_the_next_number(self):
        Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage, job_number="29000117")
        r = self.client.get(reverse("job_numbers"))
        self.assertContains(r, "29000118")
        self.client.post(reverse("job_numbers"), {"next_number": "29,000,118"})
        self.assertEqual(self.make().job_number, "29000118")
        r = self.client.post(reverse("job_numbers"), {"next_number": "abc"}, follow=True)
        self.assertContains(r, "digits only")
        self.assertEqual(BrandSettings.objects.get(pk=1).next_job_number, 29000119)


class ChangeJobNumberTests(HcpBase):
    def setUp(self):
        super().setUp()
        self.contact = Contact.objects.create(name="Pat Hayes")
        self.site = Property.objects.create(contact=self.contact, address="12 Oak St", city="LR")
        self.stage = StageDefinition.objects.first()
        self.job = Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage, job_number="29000117")
        self.other = Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage, job_number="29000118")
        self.url = reverse("admin:core_job_change", args=[self.job.pk]) + "?edit=1"

    def test_owner_sees_the_box_and_other_roles_do_not(self):
        self.assertContains(self.client.get(self.url), "new_job_number")
        clerk = get_user_model().objects.create_user("pm1", "p@example.com", "pw", is_staff=True)
        clerk.user_permissions.add(*Permission.objects.filter(codename__in=["view_job", "change_job"], content_type__app_label="core"))
        self.client.force_login(clerk)
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "new_job_number")

    def test_form_refuses_a_number_another_job_has_and_accepts_a_free_one(self):
        from core.admin import JobAdminForm
        bad = JobAdminForm({"new_job_number": "29000118"}, instance=self.job)
        bad.is_valid()
        self.assertIn("new_job_number", bad.errors)
        self.assertIn("already the number", bad.errors["new_job_number"][0])
        ok = JobAdminForm({"new_job_number": " 29000200 "}, instance=self.job)
        ok.is_valid()
        self.assertEqual(ok.cleaned_data["new_job_number"], "29000200")
        same = JobAdminForm({"new_job_number": "29000117"}, instance=self.job)
        same.is_valid()
        self.assertEqual(same.cleaned_data["new_job_number"], "")

    def test_saving_renumbers_the_job_notes_it_and_old_number_still_searches(self):
        from django.contrib import admin as dj_admin
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory
        from core.admin import JobAdminForm
        from core import search
        request = RequestFactory().post("/")
        request.user = self.boss
        request.session = {}
        request._messages = FallbackStorage(request)
        form = JobAdminForm({"new_job_number": "29000200"}, instance=self.job)
        self.assertTrue(form.is_valid() or "new_job_number" not in form.errors)
        dj_admin.site._registry[Job].save_model(request, self.job, form, True)
        self.job.refresh_from_db()
        self.assertEqual(self.job.job_number, "29000200")
        self.assertTrue(self.job.notes.filter(body__contains="changed from 29000117 to 29000200").exists())
        self.assertTrue(search.search("29000200")["jobs"])
        old = search.search("29000117")                                  # the number it used to have still finds it
        self.assertEqual([j["id"] for j in old["jobs"]], [self.job.pk])
        self.assertTrue(old["customers"])


class JobFormStalePageTests(HcpBase):
    """r366: a job edit page left open must not put back a stage, price or date someone else changed after it was opened."""

    def setUp(self):
        super().setUp()
        self.contact = Contact.objects.create(name="Pat Hayes")
        self.site = Property.objects.create(contact=self.contact, address="12 Oak St", city="LR")
        self.stage = StageDefinition.objects.first()
        self.job = Job.objects.create(site=self.site, primary_contact=self.contact, stage=self.stage, job_number="29000117")
        self.url = reverse("admin:core_job_change", args=[self.job.pk]) + "?edit=1"

    def form_class(self):
        from django.contrib import admin as dj_admin
        from django.test import RequestFactory
        request = RequestFactory().get(self.url)
        request.user = self.boss
        return dj_admin.site._registry[Job].get_form(request, self.job)

    def opened(self):
        """The fingerprint the edit page carries, as it was when the page was opened."""
        return self.form_class()(instance=Job.objects.get(pk=self.job.pk)).initial["opened_version"]

    def stale_error(self, token):
        form = self.form_class()({"opened_version": token}, instance=Job.objects.get(pk=self.job.pk))
        form.is_valid()
        return any("Someone else changed this job" in e for e in form.non_field_errors())

    def test_the_edit_page_carries_the_fingerprint_inside_the_form(self):
        r = self.client.get(self.url)
        html = r.content.decode()
        self.assertIn(f'name="opened_version" value="{self.opened()}"', html)
        self.assertLess(html.index('id="job_form"'), html.index('name="opened_version"'))

    def test_a_stage_move_made_after_the_page_opened_blocks_the_save(self):
        from core import pipeline
        token = self.opened()
        self.assertFalse(self.stale_error(token))
        other = StageDefinition.objects.exclude(pk=self.stage.pk).filter(applies_to="both").first()
        pipeline.move_job(Job.objects.get(pk=self.job.pk), other.pk)              # someone moves the card while the page is open
        self.assertTrue(self.stale_error(token))
        self.assertFalse(self.stale_error(self.opened()))                         # opening it again lets them save

    def test_changes_made_any_way_count_but_fields_not_on_the_form_do_not(self):
        token = self.opened()
        Job.objects.filter(pk=self.job.pk).update(qbo_cost_cents=12345)           # not on the form: no reason to stop anyone
        self.assertFalse(self.stale_error(token))
        Job.objects.filter(pk=self.job.pk).update(contract_total_cents=990000)    # a bulk change that skips updated_at still counts
        self.assertTrue(self.stale_error(token))

    def test_no_fingerprint_means_no_check(self):
        Job.objects.filter(pk=self.job.pk).update(contract_total_cents=990000)
        self.assertFalse(self.stale_error(""))


class JobOverviewTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.j = self.job("scheduled", name="Pat Hayes", contract_total_cents=1000000, heads_up="Call before arriving")
        self.j.primary_contact.phone = "501-555-0100"
        self.j.primary_contact.save()
        self.invoice(self.j, 600000, paid=250000)
        Note.objects.create(job=self.j, body="Gate code is 1234", pinned=True)
        now = timezone.now()
        ScheduleEntry.objects.create(job=self.j, kind="install", starts_at=now + timedelta(days=2), ends_at=now + timedelta(days=2, hours=8))
        ScheduleEntry.objects.create(job=self.j, kind="inspection", starts_at=now - timedelta(days=9), ends_at=now - timedelta(days=9) + timedelta(hours=1), status="done")
        self.change = reverse("admin:core_job_change", args=[self.j.pk])

    def test_opening_a_job_shows_the_overview_not_the_form(self):
        r = self.client.get(self.change)
        self.assertRedirects(r, reverse("job_overview", args=[self.j.pk]), fetch_redirect_response=False)
        html = self.client.get(self.change, follow=True).content.decode()
        for want in ("Pat Hayes", "Call before arriving", "$10,000.00", "$2,500.00", "$7,500.00", "Gate code is 1234", "tel:5015550100", "Edit", "Earlier days (1)"):
            self.assertIn(want, html)
        self.assertNotIn('name="_save"', html)
        self.assertIn("Job numbers", html)           # the sidebar is there (it comes from the admin context)

    def test_shortcut_bar_links_to_the_form_tabs(self):
        html = self.client.get(reverse("job_overview", args=[self.j.pk])).content.decode()
        # where Overview already shows the section itself, the shortcut jumps there instead of opening the form
        for anchor in ("jo-schedule", "jo-estimates", "jo-invoices", "jo-materials", "jo-notes"):
            self.assertIn(f'href="#{anchor}"', html)
        # Time and Subs have no section of their own on Overview, so they still open the form tab (clearly marked as such)
        for tab in ("time_entries", "sub_work_orders"):
            self.assertIn(f"?edit=1#{tab}", html)
        self.assertIn("Opens the job form", html)
        # the tab names are the form's own inline prefixes, so Unfold opens the right tab
        form = self.client.get(self.change + "?edit=1")
        prefixes = {fs.formset.prefix for fs in form.context["inline_admin_formsets"]}
        self.assertTrue({"schedule_entries", "estimates", "invoices", "material_orders", "time_entries", "sub_work_orders", "notes"} <= prefixes)

    def test_edit_button_opens_the_form(self):
        r = self.client.get(self.change + "?edit=1")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'name="_save"')

    def test_saving_returns_to_the_overview(self):
        r = self.client.get(self.change + "?edit=1")
        # post only what the form needs, the way the edit page does
        form = r.context["adminform"].form
        post = {}
        for name, field in form.fields.items():
            val = form.initial.get(name)
            if val is not None and not hasattr(val, "pk") and not isinstance(val, (list, dict)):
                post[name] = val
        post.update({"site": self.j.site_id, "primary_contact": self.j.primary_contact_id, "stage": self.j.stage_id, "job_type": self.j.job_type,
                     "heads_up": "Call first", "contract_total_cents": 1000000})
        for prefix in [fs.formset.prefix for fs in r.context["inline_admin_formsets"]]:
            post.update({f"{prefix}-TOTAL_FORMS": 0, f"{prefix}-INITIAL_FORMS": 0, f"{prefix}-MIN_NUM_FORMS": 0, f"{prefix}-MAX_NUM_FORMS": 1000})
        r = self.client.post(self.change + "?edit=1", {**post, "_save": "Save"})
        self.assertRedirects(r, reverse("job_overview", args=[self.j.pk]), fetch_redirect_response=False)
        self.j.refresh_from_db()
        self.assertEqual(self.j.heads_up, "Call first")

    def test_money_hidden_without_invoice_permission(self):
        self.limited_user("view_job", "view_property", "view_contact", "view_scheduleentry", "view_note")
        html = self.client.get(reverse("job_overview", args=[self.j.pk])).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertNotIn("contract total", html)
        self.assertNotIn(">Edit<", html)

    def test_needs_permission_and_unknown_job(self):
        self.limited_user("view_contact")
        self.assertEqual(self.client.get(reverse("job_overview", args=[self.j.pk])).status_code, 403)
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("job_overview", args=[999999])).status_code, 404)

    def test_data_layer(self):
        from core import job_overview
        d = job_overview.build(self.j)
        self.assertEqual((d["money"]["contract"], d["money"]["collected"], d["money"]["to_collect"], d["money"]["invoiced"]), (1000000, 250000, 750000, 600000))
        self.assertEqual((len(d["upcoming"]), len(d["earlier"]), d["counts"]["visits"], d["counts"]["notes"]), (1, 1, 2, 1))
