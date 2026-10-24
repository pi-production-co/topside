"""
How bills change a job's cost (accounting A4). Used by Job.cost_summary(); pure data, no HTML.

Decision (Jules, Phase A): a bill linked to a purchase order REPLACES that order's amount in job cost; bill lines coded to a job that are not
linked to an order ADD to it. Change the rule here if it needs to change: it is the only place it lives.

* Materials: for each non-draft purchase order on the job that has at least one open linked bill, the order's ordered amount is swapped for
  the billed amount (that order's bill lines coded to this job or to no job). Orders with no bill keep their ordered amount.
* Other costs: lines of open supplier bills that are not linked to an order and are coded to this job. Lines of linked bills coded to a
  DIFFERENT job than the order's count on that other job.
* Subcontractor bills are not counted here: paying one writes sub payments, which cost_summary already counts (core/bills.py).
* Voided bills never count.
"""
from decimal import Decimal

from django.db.models import DecimalField, ExpressionWrapper, F, Sum

from .models import Bill, BillLine, MaterialOrder, MaterialOrderLine


def _ordered(order):
    t = MaterialOrderLine.objects.filter(order=order).aggregate(
        t=Sum(ExpressionWrapper(F("quantity") * F("unit_cost_cents"), output_field=DecimalField(max_digits=20, decimal_places=2))))["t"] or Decimal(0)
    return int(Decimal(t).quantize(Decimal(1)))


def _open_supplier_lines():
    return BillLine.objects.filter(bill__status=Bill.Status.OPEN, bill__supplier__isnull=False)


def po_rows(job):
    """Ordered vs billed for each non-draft order on the job: [{order, ordered_cents, billed_cents, bills, billed}]."""
    rows = []
    for o in MaterialOrder.objects.filter(job=job).exclude(status=MaterialOrder.Status.DRAFT).select_related("supplier").order_by("id"):
        lines = _open_supplier_lines().filter(bill__purchase_order=o)
        mine = lines.filter(job__isnull=True) | lines.filter(job=job)
        billed = mine.aggregate(t=Sum("amount_cents"))["t"] or 0
        n = lines.values("bill").distinct().count()
        rows.append({"order": o, "ordered_cents": _ordered(o), "billed_cents": billed, "bills": n, "billed": n > 0})
    return rows


def materials_delta(job):
    """Cents to add to the job's ordered-materials figure: (billed - ordered) for billed orders, plus unlinked job-coded lines, plus
    other jobs' linked bill lines coded to this job."""
    delta = 0
    for r in po_rows(job):
        if r["billed"]:
            delta += r["billed_cents"] - r["ordered_cents"]
    return delta


def other_costs(job):
    """Open supplier-bill lines coded to this job that are not covered by one of this job's orders."""
    unlinked = _open_supplier_lines().filter(job=job, bill__purchase_order__isnull=True).aggregate(t=Sum("amount_cents"))["t"] or 0
    elsewhere = _open_supplier_lines().filter(job=job, bill__purchase_order__isnull=False).exclude(bill__purchase_order__job=job).aggregate(t=Sum("amount_cents"))["t"] or 0
    return unlinked + elsewhere
