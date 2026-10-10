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
