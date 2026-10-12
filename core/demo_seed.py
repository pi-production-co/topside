"""
Invoices and payments for the demo copy.

A Housecall Pro export has job amounts but no invoices or payments, so imported jobs show nothing collected. For the demo only,
this adds believable paperwork so the Money card, the unpaid-invoices page and the profit report have something to show:
  * finished (paid) jobs: one final invoice for the contract total, paid in full (one in six left half paid);
  * in-progress jobs with a price: a deposit invoice for 30%, paid.
Never run on real data: the demo_reset command is the only caller and it refuses unless CRM_DEMO=1.
"""
from datetime import timedelta

from django.utils import timezone

from .models import Invoice, InvoiceLine, Job, Payment


def add_invoices(today=None):
    """Create the demo invoices once. Returns how many invoices were made."""
    today = today or timezone.localdate()
    made = 0
    for i, job in enumerate(Job.objects.filter(contract_total_cents__gt=0, invoices__isnull=True).select_related("stage").order_by("pk")):
        key = job.stage.key
        if key == "paid":
            when = job.completed_at or today
            inv = Invoice.objects.create(job=job, kind=Invoice.Kind.FINAL, status=Invoice.Status.SENT, due_date=when + timedelta(days=30), sent_at=timezone.now())
            InvoiceLine.objects.create(invoice=inv, description="Roofing work, as contracted", quantity=1, unit_price_cents=job.contract_total_cents)
            paid = job.contract_total_cents // 2 if i % 6 == 5 else job.contract_total_cents
            Payment.objects.create(invoice=inv, method="check", amount_cents=paid, received_at=min(when + timedelta(days=5), today))
        elif key == "in_progress":
            inv = Invoice.objects.create(job=job, kind=Invoice.Kind.DEPOSIT, status=Invoice.Status.SENT, due_date=today + timedelta(days=7), sent_at=timezone.now())
            deposit = job.contract_total_cents * 3 // 10
            InvoiceLine.objects.create(invoice=inv, description="Deposit (30%)", quantity=1, unit_price_cents=deposit)
            Payment.objects.create(invoice=inv, method="card", amount_cents=deposit, received_at=today)
        else:
            continue
        made += 1
    return made


WORK_BY_KIND = {
    "inspection": [("Roof walk and photos", None, ""), ("Check flashing and vents", None, "")],
    "tearoff": [("Tear off shingles", 24, "squares"), ("Replace damaged decking", 6, "sheets"), ("Dumpster swap", None, "")],
    "install": [("Underlayment and ice shield", 24, "squares"), ("Install shingles", 24, "squares"), ("Ridge cap and vents", 60, "feet")],
    "cleanup": [("Magnet sweep", None, ""), ("Haul away debris", None, "")],
}


def add_work_items():
    """Give the demo's tear-off, install, inspection and cleanup visits a short list of work (done on finished visits). Once only."""
    from .models import ScheduleEntry, VisitLine

    made = 0
    for visit in ScheduleEntry.objects.filter(kind__in=WORK_BY_KIND, work_items__isnull=True).order_by("pk"):
        for i, (text, qty, unit) in enumerate(WORK_BY_KIND[visit.kind]):
            VisitLine.objects.create(visit=visit, description=text, quantity=qty, unit=unit, done=visit.status == "done", sort_order=i)
            made += 1
    return made


REPS = ("Dana Whitfield", "Marcus Ellery", "Priya Okonkwo")
SPLIT = (("Tear-off and disposal", 25, 15), ("Materials", 45, 28), ("Labor and install", 30, 18))   # label, % of price, % cost


def _lines(estimate, total_cents):
    from .models import EstimateLine
    used = 0
    for i, (label, pct, cost_pct) in enumerate(SPLIT):
        price = total_cents - used if i == len(SPLIT) - 1 else total_cents * pct // 100
        used += price
        EstimateLine.objects.create(estimate=estimate, description=label, quantity=1, unit_price_cents=price,
                                    unit_cost_cents=price * cost_pct // pct, sort_order=i)


def add_estimates(now=None):
    """
    Estimates for the demo's Estimates dashboard (safe to run again: it only touches jobs that have none).
      * three fictional salespeople are given the jobs round-robin;
      * every job with a price gets an accepted estimate for its contract total, accepted across the last 11 months;
      * a handful of new jobs: estimates still out (one with Good / Better / Best), drafts, and a few declined.
    Returns how many estimates were made.
    """
    from .models import Contact, Employee, Estimate, Job, StageDefinition

    now = now or timezone.now()
    reps = [Employee.objects.get_or_create(name=n, defaults={"role": Employee.Role.SALES})[0] for n in REPS]
    made = 0
    jobs = list(Job.objects.filter(contract_total_cents__gt=0, estimates__isnull=True).select_related("site", "primary_contact").order_by("pk"))
    for i, job in enumerate(jobs):
        if not job.sales_rep_id:
            job.sales_rep = reps[i % len(reps)]
            job.save(update_fields=["sales_rep"])
        when = now - timedelta(days=(i * 6) % 330 + 1)
        e = Estimate.objects.create(job=job, version=1, status=Estimate.Status.ACCEPTED, sent_at=when - timedelta(days=4), accepted_at=when)
        _lines(e, job.contract_total_cents)
        made += 1
    if not jobs or Job.objects.filter(estimates__status="sent").exists():
        return made

    def stage(key):
        return StageDefinition.objects.filter(key=key).first() or StageDefinition.objects.order_by("pk").first()
    bases = list(Job.objects.filter(contract_total_cents__gt=0).select_related("site", "primary_contact").order_by("-pk")[:14])
    plan = [("sent", 3), ("sent", 3), ("sent", 2), ("sent", 1), ("sent", "tiers"), ("draft", 1), ("draft", 0), ("declined", 6), ("declined", 20), ("declined", 35), ("declined", 50)]
    for n, (status, ago) in enumerate(plan):
        if n >= len(bases):
            break
        b = bases[n]
        job = Job.objects.create(site=b.site, primary_contact=b.primary_contact, stage=stage("awaiting_approval" if status == "sent" else "estimate" if status == "draft" else "lost"),
                                 sales_rep=reps[n % len(reps)])
        total = max(450000, b.contract_total_cents)
        stamp = now - timedelta(days=ago if isinstance(ago, int) else 2)
        sent_at = None if status == "draft" else stamp
        tiers = [("good", total * 8 // 10), ("better", total), ("best", total * 13 // 10)] if ago == "tiers" else [("single", total)]
        for tier, cents in tiers:
            e = Estimate.objects.create(job=job, version=1, tier=tier, status=status, sent_at=sent_at)
            _lines(e, cents)
            if status == "declined":
                Estimate.objects.filter(pk=e.pk).update(updated_at=stamp)
            made += 1
    return made
