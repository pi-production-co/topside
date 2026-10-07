"""
Fill the database with believable fake data so the boards have something to show.

    python manage.py seed_demo            add the demo data (once)
    python manage.py seed_demo --clear    remove the demo data again

Everything it creates is recognizable (demo contacts have source "DEMO", demo
employees have an hcp_id starting "demo-"), so --clear removes only that and
never touches records you entered yourself.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core.models import (
    Communication, Contact, Crew, Employee, EmployeePayRate, Invoice, InvoiceLine, Job, JobStageHistory, Note, Payment, Property,
    ScheduleEntry, StageDefinition, Subcontractor,
)

DEMO_SOURCE = "DEMO"
CREW_NAMES = ["Crew A", "Crew B"]
SUB_NAME = "Ridgeline Roofing (demo)"

PEOPLE = [  # name, role, hourly $
    ("Jo Whitaker", "crew_lead", 32), ("Dee Ortiz", "laborer", 22), ("Marcus Bell", "laborer", 21),
    ("Ray Castillo", "crew_lead", 31), ("Tina Park", "laborer", 22), ("Luis Vega", "laborer", 20),
    ("Sam Reyes", "sales", 0), ("Alexa Moore", "sales", 0), ("Pat Nolan", "project_manager", 0),
]

# name, address, city, job_type, stage, rep, contract $, days in stage, source
JOBS = [
    ("Hayes", "412 Maple Ln", "Little Rock", "retail", "lead", "Sam Reyes", 0, 1, "Website"),
    ("Brooks", "9 Birch Ct", "Conway", "retail", "lead", "Alexa Moore", 0, 3, "Referral"),
    ("Nguyen", "1501 Pine Ridge", "Little Rock", "insurance", "lead", "Sam Reyes", 0, 2, "Canvass"),
    ("Okafor", "77 Willow Way", "Maumelle", "retail", "inspection", "Alexa Moore", 0, 4, "Roofr"),
    ("Delgado", "310 Oak Hollow", "Benton", "insurance", "claim_filed", "Sam Reyes", 0, 9, "Storm canvass"),
    ("Whitfield", "58 Cypress Dr", "Little Rock", "insurance", "adjuster_meeting", "Alexa Moore", 0, 5, "Referral"),
    ("Rivera", "88 Cedar Ct", "Conway", "retail", "estimate", "Sam Reyes", 14850, 6, "Website"),
    ("Foster", "27 Lakeview Dr", "Little Rock", "retail", "estimate", "Alexa Moore", 9900, 21, "Referral"),
    ("Chen", "640 Ridgeway", "Bryant", "retail", "awaiting_approval", "Sam Reyes", 18500, 8, "Roofr"),
    ("Harmon", "205 Sunset Blvd", "Benton", "insurance", "supplementing", "Alexa Moore", 24200, 17, "Storm canvass"),
    ("Patel", "1130 Magnolia", "Little Rock", "retail", "contracted", "Sam Reyes", 16400, 2, "Referral"),
    ("Sullivan", "46 Elmwood", "Maumelle", "insurance", "materials_ordered", "Alexa Moore", 28750, 3, "Storm canvass"),
    ("Kowalski", "902 River Rd", "Conway", "retail", "scheduled", "Sam Reyes", 21300, 4, "Website"),
    ("Montgomery", "15 Highland Park", "Little Rock", "insurance", "scheduled", "Alexa Moore", 31200, 2, "Referral"),
    ("Tran", "233 Prairie View", "Bryant", "retail", "in_progress", "Sam Reyes", 17800, 1, "Roofr"),
    ("Blackwell", "71 Fox Run", "Benton", "insurance", "in_progress", "Alexa Moore", 26500, 2, "Storm canvass"),
    ("Anderson", "508 Church St", "Conway", "retail", "complete", "Sam Reyes", 12900, 3, "Referral"),
    ("Ibarra", "120 Mill Creek", "Little Rock", "retail", "invoiced", "Alexa Moore", 19400, 11, "Website"),
    ("Lawson", "64 Quail Hollow", "Maumelle", "insurance", "depreciation_pending", "Sam Reyes", 29800, 25, "Storm canvass"),
    ("Greer", "812 Walnut", "Bryant", "retail", "paid", "Alexa Moore", 14200, 30, "Referral"),
    ("Dalton", "39 Heron Pt", "Benton", "retail", "lost", "Sam Reyes", 0, 40, "Website"),
]


def at(day, hour, minute=0):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)), timezone.get_current_timezone())


class Command(BaseCommand):
    help = "Add (or with --clear, remove) fake demo data so the boards have something to show."

    def add_arguments(self, parser):
        parser.add_argument("--clear", action="store_true", help="Remove the demo data instead of adding it.")

    def handle(self, *args, **opts):
        if opts["clear"]:
            return self.clear()
        if Contact.objects.filter(source=DEMO_SOURCE).exists():
            raise CommandError("Demo data is already there. Run with --clear first if you want to start it over.")
        call_command("seed_stages", verbosity=0)
        with transaction.atomic():
            counts = self.build()
        self.stdout.write(self.style.SUCCESS(
            "Demo data added: {jobs} jobs, {visits} visits this week and next, {people} employees.".format(**counts)))
        self.stdout.write("Remove it any time with: python manage.py seed_demo --clear")

    # ------------------------------------------------------------------
    def clear(self):
        with transaction.atomic():
            jobs = Job.objects.filter(primary_contact__source=DEMO_SOURCE)
            n_jobs = jobs.count()
            Communication.objects.filter(contact__source=DEMO_SOURCE).delete()
            ScheduleEntry.objects.filter(job__in=jobs).delete()
            jobs.delete()
            Contact.objects.filter(source=DEMO_SOURCE).delete()
            Crew.objects.filter(name__in=CREW_NAMES, lead__hcp_id__startswith="demo-").delete()
            Subcontractor.objects.filter(company=SUB_NAME).delete()
            Employee.objects.filter(hcp_id__startswith="demo-").delete()
        self.stdout.write(self.style.SUCCESS(f"Demo data removed ({n_jobs} jobs)."))

    def build(self):
        today = timezone.localdate()
        monday = today - timedelta(days=today.weekday())
        D = lambda n: monday + timedelta(days=n)  # noqa: E731

        emp = {}
        for i, (name, role, rate) in enumerate(PEOPLE):
            e = Employee.objects.create(name=name, role=role, hcp_id=f"demo-{i}", phone=f"501-555-01{i:02d}")
            if rate:
                EmployeePayRate.objects.create(employee=e, hourly_rate_cents=rate * 100, effective_from=monday - timedelta(days=365))
            emp[name] = e

        crew_a = Crew.objects.create(name="Crew A", lead=emp["Jo Whitaker"])
        crew_a.members.set([emp["Dee Ortiz"], emp["Marcus Bell"]])
        crew_b = Crew.objects.create(name="Crew B", lead=emp["Ray Castillo"])
        crew_b.members.set([emp["Tina Park"], emp["Luis Vega"]])
        sub = Subcontractor.objects.create(
            company=SUB_NAME, trade="Roofing", contact_name="Gary Lind", phone="501-555-0199",
            default_rate_per_square_cents=6500, w9_on_file=True, coi_expires_on=today + timedelta(days=9),
        )

        jobs = {}
        for name, addr, city, jtype, stage, rep, total, days, source in JOBS:
            contact = Contact.objects.create(name=name, phone="501-555-0142", email=f"{name.lower()}@example.com", source=DEMO_SOURCE)
            site = Property.objects.create(contact=contact, address=addr, city=city, state="AR")
            stage_row = StageDefinition.objects.get(key=stage)
            job = Job.objects.create(
                site=site, primary_contact=contact, job_type=jtype, stage=stage_row, sales_rep=emp[rep],
                project_manager=emp["Pat Nolan"], lead_source=source, contract_total_cents=total * 100,
                sold_at=(today - timedelta(days=days + 5)) if total else None,
                completed_at=(today - timedelta(days=days)) if stage in ("complete", "invoiced", "depreciation_pending", "paid") else None,
            )
            h = JobStageHistory.objects.create(job=job, to_stage=stage_row)
            JobStageHistory.objects.filter(pk=h.pk).update(changed_at=timezone.now() - timedelta(days=days))
            jobs[name] = job

        for name in ("Tran", "Kowalski", "Montgomery", "Anderson"):
            prop = jobs[name].site
            prop.latitude, prop.longitude = Decimal("34.7465") + Decimal(len(name)) / 1000, Decimal("-92.2896") - Decimal(len(name)) / 1000
            prop.notes = "Gate code 4471. Park on the street, not the driveway." if name == "Tran" else ""
            prop.save()
        now = timezone.now()
        for name, chan, direction, body, days_ago in [
            ("Tran", "call", "out", "Confirmed start date, homeowner will move vehicles.", 3),
            ("Tran", "sms", "in", "Can the crew start a little after 7? Neighbors have a baby.", 2),
            ("Kowalski", "email", "out", "Sent signed contract copy and material color confirmation.", 6),
            ("Hayes", "sms", "out", "Thanks for reaching out! We can inspect Thursday afternoon.", 1),
        ]:
            Communication.objects.create(job=jobs[name], contact=jobs[name].primary_contact, channel=chan, direction=direction, body=body, sent_at=now - timedelta(days=days_ago))
        for name, kind, pct, paid_pct in [("Anderson", "final", 100, 100), ("Ibarra", "final", 100, 40), ("Tran", "deposit", 30, 30), ("Kowalski", "deposit", 30, 0)]:
            job = jobs[name]
            inv = Invoice.objects.create(job=job, kind=kind, status="sent", sent_at=now - timedelta(days=5))
            InvoiceLine.objects.create(invoice=inv, description=f"{job.get_job_type_display()} roof replacement ({kind})", quantity=1, unit_price_cents=job.contract_total_cents * pct // 100)
            if paid_pct:
                Payment.objects.create(invoice=inv, method="check", amount_cents=job.contract_total_cents * paid_pct // 100, received_at=today - timedelta(days=2), reference="Check 1042")
        Note.objects.create(job=jobs["Delgado"], body="Adjuster meeting pending. Homeowner will be home after 4pm. Dog in backyard.", pinned=True)
        Note.objects.create(job=jobs["Foster"], body="Quoted twice, price shopping. Follow up with a call.")
        Note.objects.create(job=jobs["Tran"], body="Steep pitch on back slope; bring extra harnesses.")

        S = ScheduleEntry.objects.create
        visits = [
            S(job=jobs["Tran"], kind="tearoff", starts_at=at(D(0), 7), ends_at=at(D(0), 15), assigned_crew=crew_a, status="done"),
            S(job=jobs["Tran"], kind="install", starts_at=at(D(1), 7), ends_at=at(D(2), 16), assigned_crew=crew_a),
            S(job=jobs["Tran"], kind="cleanup", starts_at=at(D(3), 8), ends_at=at(D(3), 12), assigned_crew=crew_a),
            S(job=jobs["Blackwell"], kind="tearoff", starts_at=at(D(0), 7), ends_at=at(D(0), 16), assigned_subcontractor=sub, status="done"),
            S(job=jobs["Blackwell"], kind="install", starts_at=at(D(1), 7), ends_at=at(D(3), 16), assigned_subcontractor=sub),
            S(job=jobs["Kowalski"], kind="delivery", starts_at=at(D(2), 6), ends_at=at(D(2), 8)),
            S(job=jobs["Kowalski"], kind="tearoff", starts_at=at(D(3), 7), ends_at=at(D(3), 15), assigned_crew=crew_b),
            S(job=jobs["Kowalski"], kind="install", starts_at=at(D(4), 7), ends_at=at(D(7), 15), assigned_crew=crew_b),
            S(job=jobs["Montgomery"], kind="delivery", starts_at=at(D(7), 6), ends_at=at(D(7), 8)),
            S(job=jobs["Montgomery"], kind="tearoff", starts_at=at(D(8), 7), ends_at=at(D(8), 15)),  # no crew yet: Needs assignment
            S(job=jobs["Sullivan"], kind="delivery", starts_at=at(D(9), 6), ends_at=at(D(9), 8)),
            S(job=jobs["Anderson"], kind="punch_list", starts_at=at(D(2), 9), ends_at=at(D(2), 11), assigned_crew=crew_a),  # overlaps Tran's install: a double-booking to see
            S(job=jobs["Okafor"], kind="inspection", starts_at=at(D(1), 10), ends_at=at(D(1), 11, 30)),
            S(job=jobs["Delgado"], kind="inspection", starts_at=at(D(4), 13), ends_at=at(D(4), 14, 30)),
            S(job=jobs["Hayes"], kind="walkthrough", starts_at=at(D(3), 15), ends_at=at(D(3), 16)),
            S(job=jobs["Greer"], kind="install", starts_at=at(D(0), 7), ends_at=at(D(0), 15), assigned_crew=crew_b, status="rained_out"),
        ]
        visits[12].employees.set([emp["Sam Reyes"]])   # Okafor inspection: the sales rep goes
        visits[13].employees.set([emp["Alexa Moore"]])
        visits[14].employees.set([emp["Pat Nolan"]])
        return {"jobs": len(jobs), "visits": len(visits), "people": len(emp)}
