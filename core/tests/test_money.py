"""Tests: money."""
# ruff: noqa
from .common import (
    BrandSettings,
    Contact,
    DashboardBase,
    Decimal,
    Group,
    Invoice,
    InvoiceLine,
    Job,
    MyDayBase,
    Permission,
    ProfitBase,
    Property,
    ScheduleEntry,
    Subcontractor,
    _csv,
    _io,
    date,
    datetime,
    dsheet,
    get_user_model,
    invmod,
    profitmod,
    recv,
    reverse,
    time,
    timedelta,
    timezone,
)


class UnpaidInvoiceTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.hayes = self.job("scheduled", name="Pat Hayes", address="1 Main")
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(phone="(501) 555-0123", email="pat@example.com")
        self.lee = self.job("scheduled", name="Lee Smith", address="2 Elm")

    def test_buckets_sorting_and_what_is_left_out(self):
        late10 = self.invoice(self.hayes, 100000, due=self.today - timedelta(days=10))
        late45 = self.invoice(self.lee, 250000, due=self.today - timedelta(days=45))
        soon = self.invoice(self.hayes, 50000, due=self.today + timedelta(days=3))
        today_due = self.invoice(self.hayes, 40000, due=self.today)
        later = self.invoice(self.hayes, 70000, due=self.today + timedelta(days=30))     # not a worry yet
        nodate = self.invoice(self.lee, 30000, due=None)
        self.invoice(self.hayes, 99900, status="draft", due=self.today - timedelta(days=5))
        self.invoice(self.hayes, 88800, status="void", due=self.today - timedelta(days=5))
        self.invoice(self.hayes, 77700, due=self.today - timedelta(days=5), paid=77700)  # paid in full
        r = recv.build(self.today)
        self.assertEqual([x["id"] for x in r["overdue"]], [late45.pk, late10.pk])         # most late first
        self.assertEqual([x["id"] for x in r["upcoming"]], [today_due.pk, soon.pk])
        self.assertEqual([x["id"] for x in r["undated"]], [nodate.pk])
        self.assertEqual(r["overdue_total"], "$3,500.00")
        self.assertEqual({a["label"]: a["count"] for a in r["aging"]}, {"1-30 days late": 1, "31-60 days late": 1, "61-90 days late": 0, "Over 90 days late": 0})
        self.assertEqual(r["owed_total"], "$5,400.00")                                    # every sent invoice with a balance (drafts, void, paid left out)
        self.assertNotIn(later.pk, [x["id"] for x in r["overdue"] + r["upcoming"] + r["undated"]])
        self.assertEqual(recv.build(self.today, show="overdue")["upcoming"], [])

    def test_partial_payment_uses_balance(self):
        self.invoice(self.hayes, 100000, due=self.today - timedelta(days=3), paid=40000)
        row = recv.build(self.today)["overdue"][0]
        self.assertEqual((row["balance"], row["total"], row["partly_paid"]), ("$600.00", "$1,000.00", True))
        self.assertTrue(row["last_payment"])

    def test_reminder_links(self):
        self.invoice(self.hayes, 100000, due=self.today - timedelta(days=3))
        row = recv.build(self.today)["overdue"][0]
        self.assertTrue(row["text_link"].startswith("sms:5015550123?&body=Hi%20Pat"))
        self.assertTrue(row["mail_link"].startswith("mailto:pat@example.com?subject="))
        self.assertIn("$1,000.00", row["message"])
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(sms_opt_out=True, email="")
        row = recv.build(self.today)["overdue"][0]
        self.assertEqual((row["text_link"], row["mail_link"]), ("", ""))

    def test_record_payment_button_goes_to_the_record_a_payment_page_and_needs_the_permission(self):
        inv = self.invoice(self.hayes, 100000, due=self.today - timedelta(days=3))
        html = self.client.get(reverse("unpaid_invoices")).content.decode()
        self.assertIn(f'href="{reverse("payment_new", args=[inv.pk])}"', html)
        self.assertIn("Record payment", html)
        self.assertIn("Open invoice", html)
        self.assertNotIn("Open / record payment", html)
        u = self.limited_user("view_invoice")
        self.client.force_login(get_user_model().objects.get(pk=u.pk))
        html = self.client.get(reverse("unpaid_invoices")).content.decode()
        self.assertNotIn(reverse("payment_new", args=[inv.pk]), html)
        self.assertIn("Open invoice", html)

    def test_page_dashboard_link_and_permissions(self):
        self.invoice(self.hayes, 100000, due=self.today - timedelta(days=3))
        html = self.client.get(reverse("unpaid_invoices")).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertIn("3 days late", html)
        self.assertIn("Text reminder", html)
        self.assertIn(reverse("unpaid_invoices"), self.client.get(reverse("admin:index")).content.decode())
        u = self.limited_user("view_contact")
        self.assertEqual(self.client.get(reverse("unpaid_invoices")).status_code, 403)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename="view_invoice"))
        self.client.force_login(get_user_model().objects.get(pk=u.pk))
        self.assertEqual(self.client.get(reverse("unpaid_invoices") + "?show=overdue").status_code, 200)

    def test_customer_name_is_escaped_on_page(self):
        Contact.objects.filter(pk=self.hayes.primary_contact_id).update(name="<i>X</i> Pat")
        self.invoice(self.hayes, 100000, due=self.today - timedelta(days=3))
        self.assertNotIn("<i>X</i>", self.client.get(reverse("unpaid_invoices")).content.decode())

    def test_empty_state(self):
        self.assertIn("Nothing is past due", self.client.get(reverse("unpaid_invoices")).content.decode())


class InvoicePrintTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.hayes = self.job("scheduled", name="Pat Hayes", address="1 Main")

    def test_document_numbers_and_money(self):
        inv = self.invoice(self.hayes, 100000, due=self.today + timedelta(days=5), paid=25000)
        Invoice.objects.filter(pk=inv.pk).update(tax_rate="0.1")
        doc = invmod.build(inv, today=self.today)
        self.assertEqual((doc["subtotal"], doc["tax"], doc["total"], doc["paid"], doc["balance"]), ("$1,000.00", "$100.00", "$1,100.00", "$250.00", "$850.00"))
        self.assertEqual((doc["state"], doc["number"]), ("due", f"INV-{inv.pk:04d}"))
        self.assertEqual(len(doc["payments"]), 1)

    def test_states(self):
        paid = self.invoice(self.hayes, 1000, paid=1000)
        late = self.invoice(self.hayes, 1000, due=self.today - timedelta(days=1))
        draft = self.invoice(self.hayes, 1000, status="draft")
        void = self.invoice(self.hayes, 1000, status="void")
        self.assertEqual([invmod.state(i, self.today) for i in (paid, late, draft, void)], ["paid", "overdue", "draft", "void"])

    def test_page_renders_stamp_and_never_shows_cost(self):
        BrandSettings.objects.update_or_create(pk=1, defaults={"company_name": "Summit Roofing", "invoice_terms": "Make checks payable to Summit Roofing."})
        inv = self.invoice(self.hayes, 100000, due=self.today - timedelta(days=2))
        html = self.client.get(reverse("invoice_print", args=[inv.pk])).content.decode()
        for text in ("INVOICE", "Pat Hayes", "$1,000.00", "Make checks payable", "Past due since", "Summit Roofing"):
            self.assertIn(text, html)
        paid = self.invoice(self.hayes, 5000, paid=5000)
        self.assertIn('class="stamp PAID"', self.client.get(reverse("invoice_print", args=[paid.pk])).content.decode())
        draft = self.invoice(self.hayes, 5000, status="draft")
        self.assertIn('class="stamp DRAFT"', self.client.get(reverse("invoice_print", args=[draft.pk])).content.decode())

    def test_permissions_and_missing(self):
        inv = self.invoice(self.hayes, 1000)
        self.assertEqual(self.client.get(reverse("invoice_print", args=[99999])).status_code, 404)
        u = self.limited_user("view_contact")
        self.assertEqual(self.client.get(reverse("invoice_print", args=[inv.pk])).status_code, 403)
        u.user_permissions.set(Permission.objects.filter(content_type__app_label="core", codename="view_invoice"))
        self.client.force_login(get_user_model().objects.get(pk=u.pk))
        self.assertEqual(self.client.get(reverse("invoice_print", args=[inv.pk])).status_code, 200)

    def test_description_is_escaped(self):
        inv = self.invoice(self.hayes, 1000)
        InvoiceLine.objects.filter(invoice=inv).update(description="<script>x</script>")
        self.assertNotIn("<script>x", self.client.get(reverse("invoice_print", args=[inv.pk])).content.decode())

    def test_admin_shows_print_link(self):
        inv = self.invoice(self.hayes, 1000)
        self.assertIn(reverse("invoice_print", args=[inv.pk]), self.client.get(reverse("admin:core_invoice_change", args=[inv.pk])).content.decode())
        self.assertIn(reverse("invoice_print", args=[inv.pk]), self.client.get(reverse("admin:core_invoice_changelist")).content.decode())

    def test_branding_form_has_invoice_terms(self):
        html = self.client.get(reverse("admin:core_brandsettings_change", args=[BrandSettings.objects.get_or_create(pk=1)[0].pk])).content.decode()
        self.assertIn('name="invoice_terms"', html)


class DaySheetTests(MyDayBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)
        self.day = timezone.localdate() + timedelta(days=1)
        Property.objects.filter(pk=self.job1.site_id).update(notes="Gate code 4471")
        Contact.objects.filter(pk=self.job1.primary_contact_id).update(phone="(501) 555-0123")

    def at_day(self, hour):
        return timezone.make_aware(datetime.combine(self.day, time(hour, 0)))

    def entry(self, job=None, h=8, hours=4, **kw):
        kw.setdefault("assigned_crew", self.crew)
        named = kw.pop("named", None)
        e = ScheduleEntry.objects.create(job=job or self.job1, kind=kw.pop("kind", "install"), starts_at=self.at_day(h), ends_at=self.at_day(h) + timedelta(hours=hours), **kw)
        if named:
            e.employees.set(named)
        return e

    def test_groups_people_and_ordering(self):
        self.entry(h=13, job=self.job2)
        self.entry(h=8)
        self.entry(h=9, assigned_crew=self.other_crew, job=self.job2)
        sub = Subcontractor.objects.create(company="Gutter Guys", contact_name="Gus", phone="501-555-0199")
        self.entry(h=10, assigned_crew=None, assigned_subcontractor=sub)
        self.entry(h=11, assigned_crew=None)
        sheet = dsheet.build(self.day)
        self.assertEqual([g["title"] for g in sheet["groups"]], ["Crew A", "Crew B", "Gutter Guys", "Not assigned to anyone yet"])
        a = sheet["groups"][0]
        self.assertEqual([v["time"] for v in a["visits"]], ["8:00 AM - 12:00 PM", "1:00 PM - 5:00 PM"])
        self.assertEqual({p["name"] for p in a["people"]}, {"Lee Lead", "Al Laborer", "Bo Laborer"})
        self.assertEqual(sheet["groups"][2]["people"][0]["name"], "Gus")
        self.assertEqual(sheet["visit_count"], 5)

    def test_cancelled_and_other_days_left_out_rained_out_flagged(self):
        self.entry(status="cancelled")
        self.entry(h=9, status="rained_out", job=self.job2)
        far = ScheduleEntry.objects.create(job=self.job1, kind="install", starts_at=self.at_day(8) + timedelta(days=3), ends_at=self.at_day(12) + timedelta(days=3), assigned_crew=self.crew)
        sheet = dsheet.build(self.day)
        self.assertEqual(sheet["visit_count"], 1)
        self.assertTrue(sheet["groups"][0]["visits"][0]["flag"])
        self.assertNotIn(far.pk, [v["id"] for g in sheet["groups"] for v in g["visits"]])

    def test_visit_details_and_named_people(self):
        self.entry(notes="Dog in the back yard", named=[self.al])
        v = dsheet.build(self.day)["groups"][0]["visits"][0]
        self.assertEqual((v["customer"], v["site_notes"], v["visit_notes"], v["named"]), ("Hayes", "Gate code 4471", "Dog in the back yard", ["Al Laborer"]))
        self.assertEqual({p["name"] for p in dsheet.build(self.day)["groups"][0]["people"]}, {"Al Laborer"})

    def test_page_shows_notes_never_money_and_date_navigation(self):
        self.entry(notes="Dog in the back yard")
        Job.objects.filter(pk=self.job1.pk).update(contract_total_cents=1234500)
        html = self.client.get(reverse("day_sheet") + f"?date={self.day}").content.decode()
        for text in ("Crew A", "Gate code 4471", "Dog in the back yard", "Print all sheets", "Day before"):
            self.assertIn(text, html)
        self.assertNotIn("12,345", html)
        self.assertIn("No visits on the schedule", self.client.get(reverse("day_sheet") + f"?date={self.day + timedelta(days=30)}").content.decode())
        self.assertEqual(self.client.get(reverse("day_sheet") + "?date=garbage").status_code, 200)

    def test_notes_are_escaped_and_permissions(self):
        self.entry(notes="<script>x</script>")
        self.assertNotIn("<script>x", self.client.get(reverse("day_sheet") + f"?date={self.day}").content.decode())
        nobody = get_user_model().objects.create_user("nobody", password="pw", is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.client.get(reverse("day_sheet")).status_code, 403)
        nobody.user_permissions.set(Permission.objects.filter(codename="view_scheduleentry"))
        self.client.force_login(get_user_model().objects.get(pk=nobody.pk))
        self.assertEqual(self.client.get(reverse("day_sheet")).status_code, 200)


class ProfitNumbersTests(ProfitBase):
    def build(self, **p):
        p.setdefault("period", "all")
        return profitmod.build(p, today=self.today)

    def test_matches_the_job_forms_cost_summary(self):
        a = self.done()
        self.material(a, Decimal("12.5"), 4567)
        self.material(a, 3, 1000, status="draft")                  # drafts never count
        self.hours(a, 8)
        self.hours(a, 2, approved=False)
        self.hours(a, 5, closed=False)                             # still clocked in: not counted yet
        self.sub_pay(a, 200000)
        self.sub_pay(a, 50000, kind="final")
        self.sub_pay(a, 30000, kind="chargeback")
        self.invoice(a, 600000, paid=250000)
        b = self.done(name="Lee Smith", address="2 Elm", contract=0)
        self.material(b, 1, 999)
        for job in (a, b):
            row = next(r for r in self.build()["rows"] if r["id"] == job.pk)
            cs = job.cost_summary()
            self.assertEqual(
                (row["contract"], row["collected"], row["materials"], row["labor"], row["subs"], row["cost"], row["margin"], row["pct"], row["unapproved"]),
                (cs["contract_total_cents"], cs["collected_cents"], cs["materials_cents"], cs["in_house_labor_cents"], cs["sub_labor_cents"],
                 cs["total_cost_cents"], cs["margin_cents"], cs["margin_pct"], cs["unapproved_time_entries"]), job.job_number)
        row = next(r for r in self.build()["rows"] if r["id"] == a.pk)
        self.assertEqual((row["labor"], row["hours"], row["subs"], row["unapproved"]), (0, 10.0, 220000, 1))      # labor is hours (8 + 2 unapproved; the open one is not counted), no dollars

    def test_flags(self):
        loss = self.done(name="Loss", contract=100000)
        self.material(loss, 1, 150000)
        nocost = self.done(name="NoCost", address="3", contract=100000)
        nocontract = self.done(name="NoContract", address="4", contract=0)
        unappr = self.done(name="Unappr", address="5", contract=500000)
        self.material(unappr, 1, 1000)                                 # hours alone no longer count as a cost
        self.hours(unappr, 1, approved=False)
        flags = {r["customer"]: r["flags"] for r in self.build()["rows"]}
        self.assertEqual(flags["Loss"], ["loss"])
        self.assertEqual(flags["NoCost"], ["no_costs"])
        self.assertEqual(flags["NoContract"], ["no_contract"])
        self.assertEqual(flags["Unappr"], ["unapproved"])
        t = self.build()["total"]
        self.assertEqual((t["losses"], t["no_costs"], t["no_contract"], t["unapproved_jobs"]), (1, 1, 1, 1))

    def test_totals_and_percent_ignore_jobs_without_a_contract(self):
        a = self.done(contract=1000000)
        self.material(a, 1, 400000)                                # margin 600000
        b = self.done(name="B", address="2", contract=0)
        self.material(b, 1, 50000)                                 # a cost with nothing sold: counts in cost, not in %
        t = self.build()["total"]
        self.assertEqual((t["jobs"], t["contract"], t["cost"], t["margin"]), (2, 1000000, 450000, 550000))
        self.assertEqual(t["pct"], 60.0)

    def test_period_and_basis(self):
        self.done(name="Recent", address="1", completed=date(2026, 10, 1), sold=date(2025, 12, 1))
        self.done(name="Old", address="2", completed=date(2025, 6, 1), sold=date(2025, 5, 1))
        self.job("estimate", name="Open", address="3", contract_total_cents=1)                # never completed: never in the report
        names = lambda **p: sorted(r["customer"] for r in self.build(**p)["rows"])            # noqa: E731
        self.assertEqual(names(period="ytd"), ["Recent"])
        self.assertEqual(names(period="last_year"), ["Old"])
        self.assertEqual(names(period="30d"), ["Recent"])
        self.assertEqual(names(period="all"), ["Old", "Recent"])
        self.assertEqual(names(period="ytd", basis="sold"), [])                                # Recent was sold last year
        self.assertEqual(names(period="last_year", basis="sold"), ["Old", "Recent"])
        self.assertEqual(names(period="90d"), ["Recent"])

    def test_type_rep_and_search_filters(self):
        self.done(name="Retail Rita", address="1 Oak", sales_rep=self.rep)
        self.done(name="Claim Carl", address="2 Pine", job_type="insurance")
        names = lambda **p: sorted(r["customer"] for r in self.build(**p)["rows"])            # noqa: E731
        self.assertEqual(names(type="insurance"), ["Claim Carl"])
        self.assertEqual(names(rep=str(self.rep.pk)), ["Retail Rita"])
        self.assertEqual(names(q="pine"), ["Claim Carl"])
        self.assertEqual(names(q="rita"), ["Retail Rita"])
        self.assertEqual(self.build(rep="x", type="bogus")["filters"]["rep"], None)

    def test_sorts(self):
        small = self.done(name="Small", address="1", contract=100000, completed=date(2026, 9, 1))
        self.material(small, 1, 120000)                            # -20%
        big = self.done(name="Big", address="2", contract=2000000, completed=date(2026, 9, 3))
        self.material(big, 1, 500000)                              # 75%
        mid = self.done(name="Mid", address="3", contract=1000000, completed=date(2026, 9, 2))
        self.material(mid, 1, 600000)                              # 40%
        order = lambda s: [r["customer"] for r in self.build(sort=s)["rows"]]                 # noqa: E731
        self.assertEqual(order("newest"), ["Big", "Mid", "Small"])
        self.assertEqual(order("worst"), ["Small", "Mid", "Big"])
        self.assertEqual(order("best"), ["Big", "Mid", "Small"])
        self.assertEqual(order("margin"), ["Big", "Mid", "Small"])
        self.assertEqual(order("loss"), ["Small", "Mid", "Big"])
        self.assertEqual(order("contract"), ["Big", "Mid", "Small"])

    def test_clean_falls_back_on_nonsense(self):
        f = profitmod.clean({"basis": "x", "period": "x", "sort": "x", "type": "x", "rep": "-1", "q": "  " + "z" * 300})
        self.assertEqual((f["basis"], f["period"], f["sort"], f["type"], f["rep"]), ("completed", "ytd", "newest", "", None))
        self.assertEqual(len(f["q"]), 100)

    def test_groups(self):
        self.done(name="A", address="1", sales_rep=self.rep, contract=300000)
        self.done(name="B", address="2", contract=500000, job_type="insurance")
        r = self.build()
        self.assertEqual([g["name"] for g in r["by_rep"]], ["No estimator", "Sam Sales"])
        self.assertEqual([g["name"] for g in r["by_type"]], ["Insurance", "Re-roof"])


class ProfitCsvTests(ProfitBase):
    def test_csv_rows_total_and_formula_guard(self):
        a = self.done(name="=HYPERLINK(\"x\")", address="@home", contract=1000000)
        self.material(a, 1, 250050)
        text = profitmod.as_csv(profitmod.build({"period": "all"}, today=self.today))
        import csv as _csv, io as _io
        rows = list(_csv.reader(_io.StringIO(text)))
        self.assertEqual(rows[0][0], "Job")
        self.assertEqual(rows[1][1], "'=HYPERLINK(\"x\")")
        self.assertEqual(rows[1][2], "'@home")
        self.assertEqual((rows[1][8], rows[1][10], rows[1][13], rows[1][14], rows[1][15]), ("10000.00", "2500.50", "2500.50", "7499.50", "75.0"))
        self.assertEqual((rows[-1][0], rows[-1][8], rows[-1][14]), ("TOTAL", "10000.00", "7499.50"))

    def test_empty_report_still_has_header_and_total(self):
        rows = profitmod.as_csv(profitmod.build({"period": "all"}, today=self.today)).strip().splitlines()
        self.assertEqual(len(rows), 2)


class ProfitPageTests(ProfitBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("profit_report")
        self.job_a = self.done(name="Pat Hayes", address="1 Main", completed=timezone.localdate())
        self.material(self.job_a, 1, 400000)

    def test_page_shows_numbers_and_links(self):
        html = self.client.get(self.url).content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertIn("$10,000.00", html)
        self.assertIn("$4,000.00", html)
        self.assertIn("60.0%", html)
        self.assertIn("format=csv", html)
        self.assertIn("print=1", html)
        self.assertIn(reverse("admin:core_job_change", args=[self.job_a.pk]), html)

    def test_csv_download(self):
        r = self.client.get(self.url + "?format=csv")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r["Content-Type"].startswith("text/csv"))
        self.assertIn("attachment; filename=\"job-profit-", r["Content-Disposition"])
        self.assertIn("Pat Hayes", r.content.decode())

    def test_print_view_has_no_job_links_and_is_marked_confidential(self):
        html = self.client.get(self.url + "?print=1").content.decode()
        self.assertIn("Pat Hayes", html)
        self.assertIn("Confidential", html)
        self.assertNotIn(reverse("admin:core_job_change", args=[self.job_a.pk]), html)

    def test_names_are_escaped(self):
        Contact.objects.filter(pk=self.job_a.primary_contact_id).update(name="<i>X</i> Pat")
        for suffix in ("", "?print=1"):
            self.assertNotIn("<i>X</i>", self.client.get(self.url + suffix).content.decode())

    def test_empty_state(self):
        html = self.client.get(self.url + "?type=insurance").content.decode()
        self.assertIn("No jobs match", html)

    def test_bad_filters_do_not_break_the_page(self):
        self.assertEqual(self.client.get(self.url + "?period=zzz&sort=zzz&rep=abc&basis=").status_code, 200)

    def test_who_may_see_it(self):
        self.assertIn(self.url, self.client.get(reverse("admin:index")).content.decode())
        from ..roles import ensure_groups, group_name, may_profit
        ensure_groups()
        allowed = {"owner": True, "office": True, "pm": True, "sales": False, "dispatcher": False, "crew_lead": False, "laborer": False}
        for i, (role, ok) in enumerate(allowed.items()):
            with self.subTest(role=role):
                u = get_user_model().objects.create_user(f"u{i}", password="pw", is_staff=True)
                u.groups.add(Group.objects.get(name=group_name(role)))
                u = get_user_model().objects.get(pk=u.pk)
                self.assertEqual(may_profit(u), ok)
                self.client.force_login(u)
                self.assertEqual(self.client.get(self.url).status_code, 200 if ok else 403)
                self.assertEqual(self.client.get(self.url + "?format=csv").status_code, 200 if ok else 403)
                self.assertEqual(self.client.get(self.url + "?print=1").status_code, 200 if ok else 403)

    def test_limited_user_denied_and_anonymous_redirected(self):
        self.limited_user("view_invoice")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
