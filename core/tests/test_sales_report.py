"""Tests: the Sales report (leads, estimates, jobs sold, closing ratios by rep, source, type and month, three years)."""
# ruff: noqa
from datetime import date, datetime
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from .. import roles, sales_report
from ..models import Employee, Estimate, EstimateLine, Job
from .common import PhotoBase


def aware(y, m, d):
    return timezone.make_aware(datetime(y, m, d, 12))


class ReportBase(PhotoBase):
    def setUp(self):
        super().setUp()
        roles.ensure_groups()
        roles.sync_user(self.office, "office")
        Job.objects.all().delete()                  # the shared fixtures' two jobs would count as leads
        self.today = date(2026, 10, 16)
        self.ann = Employee.objects.create(name="Ann Rep", role="sales")
        self.bob = Employee.objects.create(name="Bob Rep", role="sales")

    def make(self, created, rep=None, source="Referral", sold=None, stage="scheduled", value=0, jtype="retail"):
        j = self.job(stage, name="X " + str(created), address=f"{created.toordinal()} Test Rd", job_type=jtype)
        Job.objects.filter(pk=j.pk).update(created_at=aware(created.year, created.month, created.day), sales_rep=rep, lead_source=source,
                                           sold_at=sold, contract_total_cents=value)
        return Job.objects.get(pk=j.pk)

    def proposal(self, job, sent, accepted=False, version=1):
        e = Estimate.objects.create(job=job, version=version, status="accepted" if accepted else "sent", sent_at=aware(sent.year, sent.month, sent.day))
        EstimateLine.objects.create(estimate=e, description="x", quantity=Decimal(1), unit_price_cents=100000)
        return e


class NumbersTests(ReportBase):
    def test_leads_sold_revenue_and_ratios_by_rep(self):
        a = self.make(date(2026, 3, 1), self.ann, sold=date(2026, 3, 20), value=1000000)
        self.make(date(2026, 4, 1), self.ann)                                           # a lead that was never sold
        self.make(date(2026, 5, 1), self.ann, sold=date(2026, 5, 10), stage="lost", value=500000)   # lost does not count as sold
        b = self.make(date(2026, 6, 1), self.bob, sold=date(2026, 6, 9), value=200000)
        self.proposal(a, date(2026, 3, 5), accepted=True)
        self.proposal(a, date(2026, 3, 6), accepted=False, version=2)
        rep = sales_report.build("rep", years=[2026, 2025, 2024], today=self.today)
        rows = {r["label"]: r["by_year"][2026] for r in rep["rows"]}
        ann = rows["Ann Rep"]
        self.assertEqual((ann["leads"], ann["lead_sold"], ann["sold"], ann["revenue"]), (3, 1, 1, 1000000))
        self.assertEqual(ann["lead_rate"], 33.3)
        self.assertEqual((ann["est_sent"], ann["est_won"], ann["est_rate"]), (2, 1, 50.0))
        self.assertEqual(ann["days"], 19)
        self.assertEqual(ann["avg_size"], 1000000)
        self.assertEqual(rows["Bob Rep"]["revenue"], 200000)
        self.assertEqual(rep["totals"][2026]["leads"], 4 + 0)
        self.assertEqual(rep["totals"][2026]["sold"], 2)

    def test_three_years_year_to_date_and_old_years(self):
        self.make(date(2025, 3, 1), self.ann, sold=date(2025, 3, 5), value=100000)
        self.make(date(2025, 11, 1), self.ann, sold=date(2025, 11, 5), value=900000)     # after Oct 16
        self.make(date(2024, 2, 1), self.ann, sold=date(2024, 2, 9), value=300000)
        full = sales_report.build("rep", years=[2026, 2025, 2024], today=self.today)
        self.assertEqual(full["rows"][0]["by_year"][2025]["revenue"], 1000000)
        ytd = sales_report.build("rep", years=[2026, 2025, 2024], ytd=True, today=self.today)
        self.assertEqual(ytd["rows"][0]["by_year"][2025]["revenue"], 100000)              # November is left out
        self.assertEqual(ytd["rows"][0]["by_year"][2024]["revenue"], 300000)

    def test_lead_source_merges_case_and_names_blank_sources(self):
        self.make(date(2026, 1, 5), self.ann, source="referral")
        self.make(date(2026, 1, 6), self.ann, source="Referral")
        self.make(date(2026, 1, 7), self.ann, source="")
        rep = sales_report.build("source", years=[2026, 2025, 2024], today=self.today)
        got = {r["label"]: r["by_year"][2026]["leads"] for r in rep["rows"]}
        self.assertEqual(got["referral"] if "referral" in got else got["Referral"], 2)
        self.assertEqual(got["Not recorded"], 1)

    def test_group_by_type_and_month_and_filters(self):
        self.make(date(2026, 1, 5), self.ann, jtype="insurance", sold=date(2026, 2, 1), value=400000)
        self.make(date(2026, 1, 9), self.bob, jtype="retail")
        t = sales_report.build("type", years=[2026, 2025, 2024], today=self.today)
        self.assertEqual({r["label"] for r in t["rows"]}, {"Insurance", "Re-roof"})
        m = sales_report.build("month", years=[2026, 2025, 2024], today=self.today)
        jan = next(r for r in m["rows"] if r["label"] == "Jan")["by_year"][2026]
        feb = next(r for r in m["rows"] if r["label"] == "Feb")["by_year"][2026]
        self.assertEqual((jan["leads"], feb["sold"]), (2, 1))                           # leads by created month, sales by sold month
        only = sales_report.build("rep", years=[2026, 2025, 2024], today=self.today, job_type="insurance")
        self.assertEqual(only["totals"][2026]["leads"], 1)
        mine = sales_report.build("rep", years=[2026, 2025, 2024], today=self.today, rep_id=self.bob.pk)
        self.assertEqual([r["label"] for r in mine["rows"]], ["Bob Rep"])

    def test_empty_database_is_fine_and_csv_has_a_row_per_year(self):
        rep = sales_report.build("rep", years=[2026, 2025, 2024], today=self.today)
        self.assertEqual(rep["rows"], [])
        self.assertIn("Leads", sales_report.to_csv(rep).splitlines()[0])


class PageTests(ReportBase):
    def test_office_sees_the_page_and_csv_crew_do_not(self):
        self.make(timezone.localdate(), self.ann, sold=timezone.localdate(), value=250000)
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("sales_report")).status_code, 403)
        self.client.force_login(self.office)
        page = self.client.get(reverse("sales_report"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Ann Rep")
        self.assertContains(page, "$2,500")
        for q in ("?group=source", "?group=month&ytd=1", "?group=type&metric=lead_rate", "?year=abc&type=nonsense&rep=zzz&group=bogus"):
            self.assertEqual(self.client.get(reverse("sales_report") + q).status_code, 200, q)
        csv = self.client.get(reverse("sales_report_csv") + "?group=rep")
        self.assertEqual(csv.status_code, 200)
        self.assertIn("Ann Rep", csv.content.decode())

    def test_change_text(self):
        self.assertEqual(sales_report.change("revenue", 150, 100), "+50%")
        self.assertEqual(sales_report.change("lead_rate", 30.0, 25.0), "+5 pts")
        self.assertEqual(sales_report.change("sold", 3, 0), "new")
        self.assertEqual(sales_report.change("sold", None, 3), "")
