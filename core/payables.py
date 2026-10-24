"""
What we owe: open bills with a balance, most overdue first, in aging buckets like the receivables page (core/receivables.py).
Voided bills never count. Pure data layer (no HTML) so it can be unit-tested.
"""
from django.utils import timezone

from .estimates import money
from .models import Bill, BillLine, SubPayment, SubWorkOrder

BUCKETS = (("1-30 days late", 1, 30), ("31-60 days late", 31, 60), ("61-90 days late", 61, 90), ("Over 90 days late", 91, 10**6))
UPCOMING_DAYS = 7


def unbilled_subs():
    """Completed sub work orders with money still owed that no open bill covers yet: what the sub is owed minus what is billed minus what was
    paid outside bills (the older sub payment screen). Biggest first."""
    rows = []
    for wo in SubWorkOrder.objects.filter(status=SubWorkOrder.Status.COMPLETE).select_related("subcontractor", "job__primary_contact"):
        paid = sum(p.amount_cents if p.kind != SubPayment.Kind.CHARGEBACK else -p.amount_cents for p in wo.payments.all() if p.bill_line_id is None)
        billed = sum(ln.amount_cents for ln in BillLine.objects.filter(work_order=wo, bill__status=Bill.Status.OPEN))
        owed = wo.final_total_cents - paid - billed
        if owed > 0:
            rows.append({"wo": wo, "sub": wo.subcontractor.company, "job": wo.job.job_number, "customer": wo.job.primary_contact.name, "scope": wo.scope,
                         "owed_cents": owed, "owed": money(owed)})
    rows.sort(key=lambda r: -r["owed_cents"])
    return rows


def build(today=None):
    today = today or timezone.localdate()
    qs = (Bill.objects.filter(status=Bill.Status.OPEN).select_related("supplier", "subcontractor", "purchase_order")
          .prefetch_related("lines", "payments"))
    overdue, upcoming, later = [], [], []
    owed = 0
    vendors = {}
    for b in qs:
        balance = b.balance_cents
        if balance <= 0:
            continue
        owed += balance
        days_late = (today - b.due_date).days if b.due_date < today else 0
        row = {"id": b.pk, "vendor": b.vendor_name, "kind": "Subcontractor" if b.subcontractor_id else "Supplier", "number": b.bill_number,
               "po": b.purchase_order.po_number if b.purchase_order_id else "", "bill_date": b.bill_date, "due": b.due_date, "days_late": days_late,
               "balance_cents": balance, "balance": money(balance), "total": money(b.total_cents)}
        vendors[row["vendor"]] = vendors.get(row["vendor"], 0) + balance
        if days_late:
            overdue.append(row)
        elif (b.due_date - today).days <= UPCOMING_DAYS:
            row["due_in"] = (b.due_date - today).days
            upcoming.append(row)
        else:
            row["due_in"] = (b.due_date - today).days
            later.append(row)
    overdue.sort(key=lambda r: (-r["days_late"], -r["balance_cents"]))
    upcoming.sort(key=lambda r: (r["due_in"], -r["balance_cents"]))
    later.sort(key=lambda r: (r["due_in"], -r["balance_cents"]))
    aging = []
    for label, lo, hi in BUCKETS:
        rows = [r for r in overdue if lo <= r["days_late"] <= hi]
        cents = sum(r["balance_cents"] for r in rows)
        aging.append({"label": label, "count": len(rows), "cents": cents, "total": money(cents)})
    return {
        "overdue": overdue, "upcoming": upcoming, "later": later, "aging": aging, "today": today,
        "owed_cents": owed, "owed_total": money(owed), "overdue_cents": sum(r["balance_cents"] for r in overdue),
        "overdue_total": money(sum(r["balance_cents"] for r in overdue)),
        "unbilled_subs": unbilled_subs(),
        "by_vendor": [{"vendor": v, "total": money(c), "cents": c} for v, c in sorted(vendors.items(), key=lambda kv: -kv[1])],
    }
