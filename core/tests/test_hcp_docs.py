import io
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import hcp_docs
from core.models import Contact, Estimate, Invoice, Job, Property, StageDefinition

EST = ('Estimate #,Customer name,Options count,Employees,Estimate status,Created date,Scheduled date,Outcome,Open value,Won value,Lost value,Estimate lead source,Estimate tags\n'
       '"=""94""",Renee Barker,0,"",,2021-01-06T12:00:35-06:00,,lost,,,$0.00,,""\n'
       '"=""93""","Hodges, Breonda",1,Chris Tritt,Pro approved,2021-01-06T11:51:10-06:00,2021-01-13T11:00:00-06:00,won,,$625.00,,,""\n'
       '"=""85""",Ken Stogsdill,1,Chris Tritt,Done,2021-01-06T11:51:10-06:00,,open,$1200.00,,,,""\n'
       '"=""86""",Ken Stogsdill,2,"A, B",Declined,2021-01-06T11:51:10-06:00,,lost,,,"$900.00",,""\n'
       '"=""87""",Ken Stogsdill,1,"",Expired,2021-01-06T11:51:10-06:00,,lost,,,"$300.00",,""\n'
       '"=""88""",Nobody Here,1,"",Approved,2021-01-06T11:51:10-06:00,,won,,$100.00,,,""\n')
INV = ('Invoice #,Customer name,Invoice status,Amount due,Due date,Latest send date,Job #\n'
       'J1,Breonda Hodges,Open,$450.00,2025-08-04 10:13:01 -0500,2025-08-03 10:13:00 -0500,J1\n'
       'J1-2,Breonda Hodges,Paid,$0.00,"","",J1-2\n'
       'J2,Ken Stogsdill,Voided,$0.00,"","",J2\n'
       'ZZ9,Ken Stogsdill,Open,$75.00,"","",ZZ9\n'
       'Q7,Nobody Here,Open,$75.00,"","",Q7\n'
       'J3,Breonda Hodges,Canceled,$99.00,"","",J3\n')


def make_jobs():
    stage = StageDefinition.objects.create(key="lead", label="Lead")
    hodges = Contact.objects.create(name="Breonda Hodges")
    ken = Contact.objects.create(name="Ken Stogsdill")
    a = Property.objects.create(contact=hodges, address="1 Oak St", city="Little Rock")
    b = Property.objects.create(contact=ken, address="2 Oak St", city="Little Rock")
    j1 = Job.objects.create(site=a, name="Roof", primary_contact=hodges, stage=stage, job_number="J1")
    j2 = Job.objects.create(site=b, name="Roof", primary_contact=ken, stage=stage, job_number="J2")
    old = timezone.make_aware(timezone.datetime(2021, 1, 20, 12, 0))
    Job.objects.filter(pk__in=[j1.pk, j2.pk]).update(created_at=old)
    return j1, j2


class Parsing(TestCase):
    def test_estimates_parse_and_status(self):
        rows, skipped = hcp_docs.parse_estimates(io.StringIO(EST))
        self.assertEqual(skipped, {"never priced (no dollar amount)": 1})
        by = {r["num"]: r for r in rows}
        self.assertEqual(by["93"]["result"], "accepted")
        self.assertEqual(by["93"]["total"], 62500)
        self.assertEqual(by["85"]["result"], "no_answer")
        self.assertEqual(by["86"]["result"], "declined")
        self.assertEqual(by["87"]["result"], "no_answer")        # expired

    def test_wrong_file(self):
        with self.assertRaises(hcp_docs.DocsFileError):
            hcp_docs.parse_estimates(io.StringIO("a,b\n1,2\n"))
        with self.assertRaises(hcp_docs.DocsFileError):
            hcp_docs.parse_invoices(io.StringIO(EST))

    def test_invoices_parse(self):
        rows, counts = hcp_docs.parse_invoices(io.StringIO(INV))
        self.assertEqual(sorted(r["num"] for r in rows), ["J1", "J2", "Q7", "ZZ9"])
        self.assertEqual(counts["paid"], 1)
        self.assertEqual(counts["canceled"], 1)
        self.assertEqual(next(r for r in rows if r["num"] == "J1")["due"], "2025-08-04")


class Importing(TestCase):
    def test_estimates_end_to_end_and_history_only(self):
        j1, j2 = make_jobs()
        plan = hcp_docs.make_estimate_plan(hcp_docs.parse_estimates(io.StringIO(EST))[0])
        s = hcp_docs.summarize_estimates(plan)
        self.assertEqual((s["ready"], s["unmatched"]), (4, 1))
        made = hcp_docs.apply_estimates(hcp_docs.compact(plan)["ready"])
        self.assertEqual((made["estimates"], made["accepted"], made["declined"], made["no_answer"]), (4, 1, 1, 2))
        e = Estimate.objects.get(source_ref="HCP-93")
        self.assertEqual((e.job, e.total_cents, e.status), (j1, 62500, "accepted"))
        self.assertEqual(Estimate.objects.filter(job=j2).count(), 3)
        self.assertEqual(sorted(Estimate.objects.filter(job=j2).values_list("version", flat=True)), [1, 2, 3])
        self.assertFalse(Estimate.objects.exclude(sent_at=None).exists())
        again = hcp_docs.make_estimate_plan(hcp_docs.parse_estimates(io.StringIO(EST))[0])
        self.assertEqual(hcp_docs.summarize_estimates(again)["duplicate"], 4)
        self.assertEqual(hcp_docs.apply_estimates(hcp_docs.compact(again)["ready"]), {})

    def test_estimate_picks_first_job_after_it_and_breaks_ties(self):
        j1, _ = make_jobs()
        site = j1.site
        day = lambda d: timezone.make_aware(timezone.datetime(2021, 1, d, 12, 0))
        a = Job.objects.create(site=site, name="A", primary_contact=j1.primary_contact, stage=j1.stage)
        b = Job.objects.create(site=site, name="B", primary_contact=j1.primary_contact, stage=j1.stage)
        Job.objects.filter(pk=j1.pk).update(created_at=day(1))      # 5 days before the estimate
        Job.objects.filter(pk=a.pk).update(created_at=day(20))
        Job.objects.filter(pk=b.pk).update(created_at=day(20), contract_total_cents=5000)
        theirs = list(Job.objects.filter(primary_contact=j1.primary_contact))
        when = timezone.datetime(2021, 1, 6).date()
        job, why = hcp_docs.pick_job(theirs, when, 5000)
        self.assertEqual(job, b)                                   # tied on the 20th: the one priced at the estimate's total
        job, why = hcp_docs.pick_job(theirs, when, 9999)
        self.assertEqual(job, min((a, b), key=lambda j: j.pk))        # no price match: the one made first
        job, why = hcp_docs.pick_job([j for j in theirs if j.pk == j1.pk], when, 1)
        self.assertEqual(job, j1)                                  # nothing after: the job just before it

    def test_estimate_far_from_any_job_is_listed_not_guessed(self):
        j1, _ = make_jobs()
        Job.objects.filter(pk=j1.pk).update(created_at=timezone.now() - timedelta(days=4000))
        plan = hcp_docs.make_estimate_plan([{"num": "5", "name": "Breonda Hodges", "date": "2021-01-06", "total": 100, "result": "accepted", "options": 1, "who": "", "tags": ""}])
        self.assertEqual(plan[0]["status"], "unmatched")

    def test_invoices_end_to_end(self):
        j1, j2 = make_jobs()
        plan = hcp_docs.make_invoice_plan(hcp_docs.parse_invoices(io.StringIO(INV))[0])
        s = hcp_docs.summarize_invoices(plan)
        self.assertEqual((s["ready_open"], s["ready_void"], s["unmatched"], s["ready_customer"]), (2, 1, 1, 1))
        made = hcp_docs.apply_invoices(hcp_docs.compact(plan)["ready"])
        self.assertEqual((made["open"], made["void"], made["skipped_customer"]), (1, 1, 1))
        inv = Invoice.objects.get(source_ref="HCP-J1")
        self.assertEqual((inv.job, inv.status, inv.total_cents, inv.balance_cents), (j1, "sent", 45000, 45000))
        self.assertEqual(str(inv.due_date), "2025-08-04")
        self.assertEqual(Invoice.objects.get(source_ref="HCP-J2").status, "void")
        made = hcp_docs.apply_invoices(hcp_docs.compact(hcp_docs.make_invoice_plan(hcp_docs.parse_invoices(io.StringIO(INV))[0]))["ready"], include_customer_matches=True)
        self.assertEqual(made["open"], 1)                      # the customer-name match, now ticked
        self.assertEqual(Invoice.objects.count(), 3)


class Segments(TestCase):
    def test_segment_invoice_finds_the_merged_job(self):
        j1, j2 = make_jobs()
        Job.objects.filter(pk=j1.pk).update(job_number="29000871-1", hcp_id="29000871-1")
        Job.objects.filter(pk=j2.pk).update(job_number="555", hcp_id="555")
        rows = [{"num": "29000871-5", "name": "Breonda Hodges", "result": "open", "owed": 1000, "due": "", "sent": ""},
                {"num": "29000871", "name": "Breonda Hodges", "result": "open", "owed": 1000, "due": "", "sent": ""},
                {"num": "555-3", "name": "Ken Stogsdill", "result": "open", "owed": 1000, "due": "", "sent": ""}]
        plan = hcp_docs.make_invoice_plan(rows)
        self.assertEqual([(r["status"], r["job"]) for r in plan], [("ready", j1.pk), ("ready", j1.pk), ("ready", j2.pk)])

    def test_two_jobs_with_the_same_base_use_the_customer_name(self):
        j1, j2 = make_jobs()
        Job.objects.filter(pk=j1.pk).update(job_number="77-1", hcp_id="77-1")
        Job.objects.filter(pk=j2.pk).update(job_number="77-2", hcp_id="77-2~20210101")
        rows = [{"num": "77-9", "name": "Ken Stogsdill", "result": "open", "owed": 1, "due": "", "sent": ""},
                {"num": "77-9", "name": "Somebody Else", "result": "open", "owed": 1, "due": "", "sent": ""}]
        plan = hcp_docs.make_invoice_plan(rows)
        self.assertEqual((plan[0]["status"], plan[0]["job"]), ("ready", j2.pk))
        self.assertEqual(plan[1]["status"], "unmatched")
        self.assertIn("More than one job", plan[1]["why"])

    def test_exact_number_still_wins(self):
        j1, j2 = make_jobs()
        Job.objects.filter(pk=j1.pk).update(job_number="88", hcp_id="88")
        Job.objects.filter(pk=j2.pk).update(job_number="88-2", hcp_id="88-2")
        plan = hcp_docs.make_invoice_plan([{"num": "88-2", "name": "x", "result": "open", "owed": 1, "due": "", "sent": ""}])
        self.assertEqual(plan[0]["job"], j2.pk)


class Page(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser("own", "o@example.com", "pw")
        self.client.force_login(self.owner)

    def test_flow(self):
        make_jobs()
        r = self.client.get(reverse("hcp_docs"))
        self.assertContains(r, "Import HCP estimates")
        up = io.BytesIO(EST.encode())
        up.name = "e.csv"
        r = self.client.post(reverse("hcp_docs"), {"kind": "estimates", "report": up})
        self.assertContains(r, "what would happen")
        r = self.client.post(reverse("hcp_docs"), {"do": "import"}, follow=True)
        self.assertContains(r, "4 estimates imported")
        self.assertEqual(Estimate.objects.count(), 4)
        up = io.BytesIO(INV.encode())
        up.name = "i.csv"
        self.assertContains(self.client.post(reverse("hcp_docs"), {"kind": "invoices", "report": up}), "Open invoices to import")
        r = self.client.post(reverse("hcp_docs"), {"do": "import"}, follow=True)
        self.assertContains(r, "1 open invoices imported")

    def test_bad_file_and_permission(self):
        up = io.BytesIO(b"a,b\n1,2\n")
        up.name = "x.csv"
        r = self.client.post(reverse("hcp_docs"), {"kind": "estimates", "report": up}, follow=True)
        self.assertContains(r, "doesn&#x27;t look like")
        staff = get_user_model().objects.create_user("st", "s@example.com", "pw", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("hcp_docs")).status_code, 403)
