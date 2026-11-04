"""
Lite books: money in, money out and what is owed, worked straight from invoices, payments, material orders, time
entries and sub payments. No chart of accounts, no journal, so it works with the accounting suite switched off.
Cash basis: money counts on the day it was received or paid. "Billed" is shown beside it (sent invoices by sent date).
Vendor bills are not part of this; subs and materials come from the work orders and material orders themselves.
Pure data layer (no HTML) so it can be unit-tested.
"""
import csv
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.db.models import DecimalField, ExpressionWrapper, F, Sum
from django.utils import timezone

from .models import Invoice, MaterialOrder, MaterialOrderLine, Payment, SubPayment, TimeEntry

PERIODS = (("this_month", "This month"), ("last_month", "Last month"), ("90d", "Last 90 days"), ("ytd", "This year to date"), ("last_year", "Last year"), ("12m", "Last 12 months"))


def period(name, today):
    if name == "this_month":
        return today.replace(day=1), today
    if name == "last_month":
        end = today.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if name == "90d":
        return today - timedelta(days=90), today
    if name == "last_year":
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    if name == "12m":
        return today - timedelta(days=365), today
    return date(today.year, 1, 1), today


def _m(d):
    return d.strftime("%Y-%m")


def _months(first, last):
    out, y, m = [], first.year, first.month
    while (y, m) <= (last.year, last.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def received_total(first, last):
    """Money received minus refunds, between two dates."""
    return int(Payment.objects.filter(received_at__gte=first, received_at__lte=last).aggregate(t=Sum("amount_cents"))["t"] or 0)


def build_range(first, last):
    """Total job costs (cents) between two dates: materials ordered, labor clocked out, sub payments."""
    mats = sum(int((ln.quantity * ln.unit_cost_cents).quantize(Decimal(1))) for ln in
               MaterialOrderLine.objects.exclude(order__status=MaterialOrder.Status.DRAFT).filter(order__placed_at__date__gte=first, order__placed_at__date__lte=last))
    labor = sum(e.cost_cents for e in TimeEntry.objects.filter(clock_out__isnull=False, clock_out__date__gte=first, clock_out__date__lte=last))
    subs = sum((-s.amount_cents if s.kind == SubPayment.Kind.CHARGEBACK else s.amount_cents) for s in SubPayment.objects.filter(paid_at__gte=first, paid_at__lte=last))
    return mats + labor + subs


def build(name="ytd", today=None):
    today = today or timezone.localdate()
    name = name if name in dict(PERIODS) else "ytd"
    first, last = period(name, today)
    months = _months(first, last)
    z = lambda: {m: 0 for m in months}                                          # noqa: E731
    rec, refunds, billed, mats, labor, subs, fees = z(), z(), z(), z(), z(), z(), z()
    methods = defaultdict(int)
    types = defaultdict(lambda: {"received": 0, "cost": 0})

    for p in Payment.objects.filter(received_at__gte=first, received_at__lte=last).select_related("invoice__job"):
        k = _m(p.received_at)
        (rec if p.amount_cents >= 0 else refunds)[k] += p.amount_cents
        methods[p.get_method_display()] += p.amount_cents
        fees[k] += p.fee_cents
        types[p.invoice.job.get_job_type_display()]["received"] += p.amount_cents

    for inv in (Invoice.objects.filter(status=Invoice.Status.SENT, sent_at__date__gte=first, sent_at__date__lte=last).prefetch_related("lines")):
        billed[_m(inv.sent_at.date())] += inv.total_cents

    lines = (MaterialOrderLine.objects.exclude(order__status=MaterialOrder.Status.DRAFT)
             .filter(order__placed_at__date__gte=first, order__placed_at__date__lte=last).select_related("order__job"))
    for ln in lines:
        c = int((ln.quantity * ln.unit_cost_cents).quantize(Decimal(1)))
        mats[_m(ln.order.placed_at.date())] += c
        types[ln.order.job.get_job_type_display()]["cost"] += c

    for e in TimeEntry.objects.filter(clock_out__isnull=False, clock_out__date__gte=first, clock_out__date__lte=last).select_related("job"):
        c = e.cost_cents
        labor[_m(timezone.localtime(e.clock_out).date())] += c
        if e.job_id:
            types[e.job.get_job_type_display()]["cost"] += c

    for s in SubPayment.objects.filter(paid_at__gte=first, paid_at__lte=last).select_related("work_order__job"):
        c = -s.amount_cents if s.kind == SubPayment.Kind.CHARGEBACK else s.amount_cents
        subs[_m(s.paid_at)] += c
        types[s.work_order.job.get_job_type_display()]["cost"] += c

    rows = []
    for m in months:
        cost = mats[m] + labor[m] + subs[m]
        net_in = rec[m] + refunds[m]
        rows.append({"month": m, "label": date(int(m[:4]), int(m[5:]), 1).strftime("%b %Y"), "billed": billed[m], "received": rec[m], "refunds": refunds[m],
                     "materials": mats[m], "labor": labor[m], "subs": subs[m], "cost": cost, "net": net_in - cost, "fees": fees[m]})
    keys = ("billed", "received", "refunds", "materials", "labor", "subs", "cost", "net", "fees")
    total = {k: sum(r[k] for r in rows) for k in keys}
    by_type = sorted(({"name": k, "received": v["received"], "cost": v["cost"], "net": v["received"] - v["cost"]} for k, v in types.items()), key=lambda x: -x["received"])
    by_method = sorted(({"name": k, "cents": v} for k, v in methods.items()), key=lambda x: -x["cents"])

    from . import receivables
    r = receivables.build(today=today, show="overdue")
    owed_all = sum(x["cents"] for x in r["by_customer"])
    overdue = sum(x["cents"] for x in r["aging"])
    return {
        "name": name, "first": first, "last": last, "today": today, "rows": rows, "total": total, "by_type": by_type, "by_method": by_method,
        "aging": r["aging"], "owed": owed_all, "overdue": overdue, "not_due": owed_all - overdue, "top_owing": r["by_customer"][:10],
        "unapproved": TimeEntry.objects.filter(clock_out__isnull=False, approved_at__isnull=True, clock_out__date__gte=first, clock_out__date__lte=last).count(),
    }


def _safe(text):
    text = str(text or "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def as_csv(rep):
    out = StringIO()
    w = csv.writer(out)
    d = lambda c: f"{c / 100:.2f}"                                              # noqa: E731
    w.writerow(["Month", "Billed (sent invoices)", "Received", "Refunds", "Materials", "In-house labor", "Subcontractors", "Total costs", "Net (received minus costs)", "Card fees collected"])
    for r in rep["rows"]:
        w.writerow([r["label"], *(d(r[k]) for k in ("billed", "received", "refunds", "materials", "labor", "subs", "cost", "net", "fees"))])
    t = rep["total"]
    w.writerow(["TOTAL", *(d(t[k]) for k in ("billed", "received", "refunds", "materials", "labor", "subs", "cost", "net", "fees"))])
    w.writerow([])
    w.writerow(["Job type", "Received", "Costs", "Net"])
    for x in rep["by_type"]:
        w.writerow([_safe(x["name"]), d(x["received"]), d(x["cost"]), d(x["net"])])
    w.writerow([])
    w.writerow(["Payment method", "Received"])
    for x in rep["by_method"]:
        w.writerow([_safe(x["name"]), d(x["cents"])])
    return out.getvalue()
