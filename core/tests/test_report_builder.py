"""Tests: the report builder (jobs in any stage, estimates, prospects to conversions, saved reports, CSV)."""
# ruff: noqa
from datetime import date, timedelta
from decimal import Decimal

from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from .. import report_builder as rb
from .. import roles
from ..models import Contact, Employee, Estimate, EstimateLine, Job, Prospect, SavedReport
from .common import PhotoBase


def q(**kw):
    d = QueryDict(mutable=True)
    for k, v in kw.items():
        d.setlist(k, v if isinstance(v, list) else [v])
    return d


class ReportBase(PhotoBase):
    def setUp(self):
        super().setUp()
        roles.ensure_groups()
        roles.sync_user(self.office, "office")
        Job.objects.all().delete()
        self.ann = Employee.objects.create(name="Ann Rep", role="sales")

    def make(self, stage, name, contract=0, rep=None, **kw):
        j = self.job(stage, name=name, address=name + " Rd", job_type="retail")
        Job.objects.filter(pk=j.pk).update(contract_total_cents=contract, sales_rep=rep, **kw)
        return Job.objects.get(pk=j.pk)


class JobReports(ReportBase):
    def test_any_stage_filters_and_sort(self):
        self.make("lead", "A", 0, self.ann)
        self.make("contracted", "B", 800000, self.ann)
        self.make("lost", "C", 500000)
        self.make("paid", "D", 1500000)
        r = rb.build(rb.clean(q(subject="jobs", ff=["stage"], fo=["is"], fv=["lost"])))
        self.assertEqual(r["total"], 1)
        r = rb.build(rb.clean(q(subject="jobs", ff=["contract"], fo=["gte"], fv=["6000"], sort="contract", dir="asc")))
        self.assertEqual([x["cells"][rb.clean(q(subject="jobs"))["cols"].index("contract")] for x in r["rows"]], ["$8,000.00", "$15,000.00"])
        r = rb.build(rb.clean(q(subject="jobs", ff=["rep"], fo=["is"], fv=[str(self.ann.pk)])))
        self.assertEqual(r["total"], 2)
        r = rb.build(rb.clean(q(subject="jobs", ff=["stage"], fo=["isnot"], fv=["lost"])))
        self.assertEqual(r["total"], 3)

    def test_dates_blank_and_bad_values(self):
        self.make("complete", "A", 1, sold_at=date.today() - timedelta(days=3))
        self.make("lead", "B", 1)
        r = rb.build(rb.clean(q(subject="jobs", ff=["sold"], fo=["last"], fv=["10"])))
        self.assertEqual(r["total"], 1)
        r = rb.build(rb.clean(q(subject="jobs", ff=["sold"], fo=["blank"], fv=[""])))
        self.assertEqual(r["total"], 1)
        r = rb.build(rb.clean(q(subject="jobs", ff=["sold", "contract"], fo=["after", "gte"], fv=["nope", "abc"])))
        self.assertEqual((r["total"], len(r["problems"])), (2, 2))

    def test_unknown_fields_ignored_and_group(self):
        self.make("lead", "A", 100000)
        self.make("lead", "B", 200000)
        self.make("lost", "C", 50000)
        c = rb.clean(q(subject="jobs", ff=["bogus"], fo=["is"], fv=["x"], group="stage", c=["number", "contract", "nope"]))
        self.assertEqual((c["filters"], c["cols"]), ([], ["number", "contract"]))
        r = rb.build(c)
        names = {g["name"]: (g["count"], g["contract"]) for g in r["groups"]}
        self.assertEqual(names["Lead"], (2, 300000)) if "Lead" in names else self.assertTrue(len(names) == 2)
        self.assertEqual(r["sums"]["contract"], 350000)


class EstimateAndProspects(ReportBase):
    def test_estimate_amounts(self):
        j = self.make("estimate", "A", 0, self.ann)
        e = Estimate.objects.create(job=j, version=1, status="sent", sent_at=timezone.now())
        EstimateLine.objects.create(estimate=e, description="x", quantity=Decimal(2), unit_price_cents=100000, unit_cost_cents=60000)
        r = rb.build(rb.clean(q(subject="estimates", ff=["amount"], fo=["gte"], fv=["1500"], c=["number", "amount", "cost"])))
        self.assertEqual((r["total"], r["rows"][0]["cells"][1], r["rows"][0]["cells"][2]), (1, "$2,000.00", "$1,200.00"))
        self.assertEqual(rb.build(rb.clean(q(subject="estimates", ff=["amount"], fo=["gte"], fv=["2500"])))["total"], 0)

    def test_prospect_conversion_summary(self):
        p1 = Prospect.objects.create(name="One", source="Referral", status="qualified")
        Prospect.objects.create(name="Two", source="Referral", status="new")
        Prospect.objects.create(name="Three", source="Canvass", status="not_a_fit")
        contact, _ = p1.convert()
        Prospect.objects.filter(pk=p1.pk).update(created_at=timezone.now() - timedelta(days=10))
        j = self.job("contracted", name="Won", address="Won Rd", job_type="retail")
        Job.objects.filter(pk=j.pk).update(primary_contact=contact, sold_at=date.today(), contract_total_cents=900000)
        r = rb.build(rb.clean(q(subject="prospects", group="source")))
        g = {x["name"]: x for x in r["groups"]}
        self.assertEqual((g["Referral"]["count"], g["Referral"]["converted"], g["Referral"]["open"], g["Referral"]["rate"]), (2, 1, 1, 50.0))
        self.assertEqual((g["Referral"]["jobs_sold"], g["Referral"]["revenue"], g["Referral"]["avg_days"]), (1, 900000, 10.0))
        self.assertEqual((g["Canvass"]["not_a_fit"], g["Canvass"]["rate"], g["Canvass"]["decided_rate"]), (1, 0.0, 0.0))


class PagesAndSaved(ReportBase):
    def test_page_csv_save_open_delete(self):
        self.make("lost", "A", 100000)
        self.client.force_login(self.office)
        url = reverse("report_builder")
        self.assertContains(self.client.get(url, {"subject": "jobs"}), "Report builder")
        for p in ("prospects", "estimates"):
            self.assertEqual(self.client.get(url, {"subject": p, "group": "status"}).status_code, 200)
        csv = self.client.get(url, {"subject": "jobs", "format": "csv"})
        self.assertIn("Job number", csv.content.decode())
        r = self.client.post(reverse("report_save"), {"subject": "jobs", "ff": ["stage"], "fo": ["is"], "fv": ["lost"], "name": "Lost ones", "shared": "1"})
        self.assertEqual(r.status_code, 302)
        s = SavedReport.objects.get(name="Lost ones")
        self.assertEqual(self.client.get(reverse("report_open", args=[s.pk])).status_code, 302)
        self.client.force_login(self.cy_user)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.office)
        self.assertEqual(self.client.post(reverse("report_delete", args=[s.pk])).status_code, 302)
        self.assertFalse(SavedReport.objects.exists())

    def test_private_report_not_shared(self):
        s = SavedReport.objects.create(name="Mine", subject="jobs", query="subject=jobs", owner=self.office, shared=False)
        roles.sync_user(self.al_user, "office")
        self.client.force_login(self.al_user)
        self.assertEqual(self.client.get(reverse("report_open", args=[s.pk])).status_code, 403)


class InvoiceAndCustomerReports(ReportBase):
    def test_invoices_totals_paid_balance_and_filters(self):
        from ..models import Invoice, InvoiceLine, Payment
        j = self.make("invoiced", "A", 0, self.ann)
        inv = Invoice.objects.create(job=j, kind="final", status="sent", tax_rate=Decimal("0.0825"), due_date=date.today() - timedelta(days=5))
        InvoiceLine.objects.create(invoice=inv, description="Roof", quantity=Decimal(1), unit_price_cents=1000000)
        Payment.objects.create(invoice=inv, method="check", amount_cents=300000, received_at=date.today())
        paid = Invoice.objects.create(job=j, kind="deposit", status="sent")
        InvoiceLine.objects.create(invoice=paid, description="Dep", quantity=Decimal(1), unit_price_cents=50000)
        Payment.objects.create(invoice=paid, method="cash", amount_cents=50000, received_at=date.today())
        self.assertEqual((inv.total_cents, inv.balance_cents), (1082500, 782500))
        cols = ["number", "total", "paid", "balance"]
        r = rb.build(rb.clean(q(subject="invoices", ff=["balance"], fo=["gte"], fv=["0.01"], c=cols)))
        self.assertEqual(r["total"], 1)
        self.assertEqual(r["rows"][0]["cells"], [f"INV-{inv.pk:04d}", "$10,825.00", "$3,000.00", "$7,825.00"])
        r = rb.build(rb.clean(q(subject="invoices", group="status", c=cols)))
        g = {x["name"]: x for x in r["groups"]}
        self.assertEqual((g["Sent"]["count"], g["Sent"]["total"], g["Sent"]["balance"]), (2, 1132500, 782500))
        self.assertEqual(r["sums"]["balance"], 782500)

    def test_customers_with_jobs_and_source(self):
        a = self.make("lead", "A", 100000)
        self.make("lead", "B", 250000)
        c = a.primary_contact
        Contact.objects.filter(pk=c.pk).update(source="Referral", sms_opt_out=True)
        r = rb.build(rb.clean(q(subject="customers", ff=["jobs"], fo=["gte"], fv=["1"], c=["name", "jobs", "contract", "city"])))
        self.assertGreaterEqual(r["total"], 1)
        r = rb.build(rb.clean(q(subject="customers", ff=["notext"], fo=["yes"], fv=[""], c=["name", "source", "contract"])))
        self.assertEqual((r["total"], r["rows"][0]["cells"][1]), (1, "Referral"))
        r = rb.build(rb.clean(q(subject="customers", group="source")))
        self.assertTrue(any(g["name"] == "Referral" for g in r["groups"]))

    def test_pages_open_for_new_subjects(self):
        self.client.force_login(self.office)
        for s in ("invoices", "customers"):
            self.assertEqual(self.client.get(reverse("report_builder"), {"subject": s}).status_code, 200)
            self.assertEqual(self.client.get(reverse("report_builder"), {"subject": s, "format": "csv"}).status_code, 200)
