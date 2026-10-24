"""
How bills change a job's cost (accounting A4). Used by Job.cost_summary(); pure data, no HTML.

Decision (Jules, Phase A): a bill linked to a purchase order REPLACES that order's amount in job cost; bill lines coded to a job that are not
linked to an order ADD to it. Change the rule here if it needs to change: it is the only place it lives.

* Materials: for each non-draft purchase order on the job that has at least one open linked bill, the order's ordered amount is swapped for
  the billed amount (that order's bill lines coded to this job or to no job). Orders with no bill keep their ordered amount.
* Other costs: lines of open supplier bills that are not linked to an order and are coded to this job. Lines of linked bills coded to a
  DIFFERENT job than the order's count on that other job.
* Subcontractor cost follows accrual: an open subcontractor bill's lines count on the work order's job when the bill is entered, not when paid.
  Money paid to subs outside bills (the older Sub payment screen) still counts as paid. Sub payments written by paying a bill are not counted
  again (core/bills.py marks them with bill_line).
* Voided bills never count.
"""
from decimal import Decimal

from django.db.models import DecimalField, ExpressionWrapper, F, Sum

from .models import Bill, BillLine, MaterialOrder, MaterialOrderLine, SubPayment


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


def bulk(job_ids):
    """For each job id: {"materials_delta", "other", "subs"} in cents, from a handful of queries (used by Job.cost_summary and the profit reports).

    materials_delta: swap each billed order's ordered amount for its billed amount (see the module note).
    other: open supplier-bill lines coded to the job that are not covered by one of the job's own orders.
    subs: what subcontractors cost the job: money paid outside bills (the older Sub payment screen, less chargebacks) plus open subcontractor bill
          lines on the job's work orders (counted when billed, not when paid). Sub payments written by paying a bill are skipped: the bill counts.
    """
    ids = list(job_ids)
    out = {i: {"materials_delta": 0, "other": 0, "subs": 0} for i in ids}
    if not ids:
        return out
    orders = {o.pk: o for o in MaterialOrder.objects.filter(job_id__in=ids).exclude(status=MaterialOrder.Status.DRAFT)}
    if orders:
        ordered = {r["order_id"]: int(Decimal(r["t"] or 0).quantize(Decimal(1))) for r in MaterialOrderLine.objects.filter(order_id__in=list(orders)).values("order_id").annotate(
            t=Sum(ExpressionWrapper(F("quantity") * F("unit_cost_cents"), output_field=DecimalField(max_digits=20, decimal_places=2))))}
        billed, has_bill = {}, set()
        for r in _open_supplier_lines().filter(bill__purchase_order_id__in=list(orders)).values("bill__purchase_order_id", "job_id").annotate(t=Sum("amount_cents")):
            oid = r["bill__purchase_order_id"]
            has_bill.add(oid)
            if r["job_id"] is None or r["job_id"] == orders[oid].job_id:
                billed[oid] = billed.get(oid, 0) + r["t"]
        for oid in has_bill:
            out[orders[oid].job_id]["materials_delta"] += billed.get(oid, 0) - ordered.get(oid, 0)
    for r in _open_supplier_lines().filter(job_id__in=ids, bill__purchase_order__isnull=True).values("job_id").annotate(t=Sum("amount_cents")):
        out[r["job_id"]]["other"] += r["t"]
    for r in (_open_supplier_lines().filter(job_id__in=ids, bill__purchase_order__isnull=False).exclude(bill__purchase_order__job_id=F("job_id"))
              .values("job_id").annotate(t=Sum("amount_cents"))):
        out[r["job_id"]]["other"] += r["t"]
    for r in SubPayment.objects.filter(work_order__job_id__in=ids, bill_line__isnull=True).values("work_order__job_id", "kind").annotate(t=Sum("amount_cents")):
        sign = -1 if r["kind"] == SubPayment.Kind.CHARGEBACK else 1
        out[r["work_order__job_id"]]["subs"] += sign * r["t"]
    for r in BillLine.objects.filter(bill__status=Bill.Status.OPEN, bill__subcontractor__isnull=False, work_order__job_id__in=ids).values("work_order__job_id").annotate(t=Sum("amount_cents")):
        out[r["work_order__job_id"]]["subs"] += r["t"]
    return out


def materials_delta(job):
    return bulk([job.pk])[job.pk]["materials_delta"]


def other_costs(job):
    return bulk([job.pk])[job.pk]["other"]


def sub_costs(job):
    return bulk([job.pk])[job.pk]["subs"]
