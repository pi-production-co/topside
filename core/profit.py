"""
Job profit report: what each job brought in, what it cost, and what was left.

Uses the same rules as the job form's cost summary (Job.cost_summary): materials on ordered (non-draft) orders,
in-house labor as hours x the pay rate saved on each time entry, and subcontractor payments less chargebacks.
It is worked out for many jobs at once here, and a test keeps the two in agreement. Labor is wages only: no payroll
taxes, insurance or overhead. Pure data layer (no HTML) so it can be unit-tested.
"""
import csv
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum

from .models import Employee, Job, MaterialOrder, MaterialOrderLine, Payment, TimeEntry

BASES = (("completed", "Finished (completed date)"), ("sold", "Sold (sold date)"))
PERIODS = (("30d", "Last 30 days"), ("90d", "Last 90 days"), ("ytd", "This year"), ("last_year", "Last year"), ("all", "All time"))
SORTS = (("newest", "Newest first"), ("worst", "Lowest margin % first"), ("best", "Highest margin % first"),
         ("margin", "Biggest margin $"), ("loss", "Biggest loss first"), ("contract", "Biggest contract"))


def money(cents):
    c = int(cents or 0)
    return f"-${abs(c) / 100:,.2f}" if c < 0 else f"${c / 100:,.2f}"


def _period(period, today):
    if period == "30d":
        return today - timedelta(days=30), today
    if period == "90d":
        return today - timedelta(days=90), today
    if period == "ytd":
        return date(today.year, 1, 1), today
    if period == "last_year":
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    return None, None


def clean(params):
    """Turn what came in the address into safe, known choices."""
    get = params.get
    basis = get("basis") if get("basis") in dict(BASES) else "completed"
    period = get("period") if get("period") in dict(PERIODS) else "ytd"
    sort = get("sort") if get("sort") in dict(SORTS) else "newest"
    jtype = get("type") if get("type") in dict(Job.JobType.choices) else ""
    rep = get("rep", "")
    rep = int(rep) if str(rep).isdigit() else None
    return {"basis": basis, "period": period, "sort": sort, "type": jtype, "rep": rep, "q": (get("q", "") or "").strip()[:100]}


def _materials(job_ids):
    rows = (MaterialOrderLine.objects.filter(order__job_id__in=job_ids).exclude(order__status=MaterialOrder.Status.DRAFT)
            .values("order__job_id")
            .annotate(t=Sum(ExpressionWrapper(F("quantity") * F("unit_cost_cents"), output_field=DecimalField(max_digits=20, decimal_places=2)))))
    return {r["order__job_id"]: int(Decimal(r["t"] or 0).quantize(Decimal(1))) for r in rows}


def build(params, today=None):
    from django.utils import timezone

    today = today or timezone.localdate()
    f = clean(params)
    field = "completed_at" if f["basis"] == "completed" else "sold_at"
    lo, hi = _period(f["period"], today)
    qs = Job.objects.select_related("primary_contact", "site", "stage", "sales_rep").filter(**{f"{field}__isnull": False}).filter(Q(hcp_id="") | Q(qbo_cost_cents__isnull=False))   # imported jobs have no costs here unless QuickBooks supplied one
    if lo:
        qs = qs.filter(**{f"{field}__gte": lo, f"{field}__lte": hi})
    if f["type"]:
        qs = qs.filter(job_type=f["type"])
    if f["rep"]:
        qs = qs.filter(sales_rep_id=f["rep"])
    if f["q"]:
        qs = qs.filter(Q(job_number__icontains=f["q"]) | Q(site__address__icontains=f["q"]) | Q(primary_contact__name__icontains=f["q"]))
    jobs = list(qs)
    ids = [j.pk for j in jobs]

    collected = {r["invoice__job_id"]: r["t"] for r in Payment.objects.filter(invoice__job_id__in=ids).values("invoice__job_id").annotate(t=Sum("amount_cents"))}
    materials = _materials(ids)
    hours, unapproved = {}, {}
    for e in TimeEntry.objects.filter(job_id__in=ids, clock_out__isnull=False):
        hours[e.job_id] = hours.get(e.job_id, 0) + float(e.hours)
        if not e.approved_at:
            unapproved[e.job_id] = unapproved.get(e.job_id, 0) + 1
    from . import job_bill_cost                                      # the same bill rules as Job.cost_summary, so every report agrees
    bc = job_bill_cost.bulk(ids)
    subs = {i: v["subs"] for i, v in bc.items()}

    from .models import BrandSettings
    fees_counted = bool(BrandSettings.objects.filter(pk=1).values_list("card_fees_in_margin", flat=True).first())
    rows = []
    for j in jobs:
        mat, lab, sub = materials.get(j.pk, 0) + bc[j.pk]["materials_delta"], 0, subs.get(j.pk, 0)      # in-house labor has no dollars here: pay is kept in QuickBooks
        cost = mat + lab + sub + bc[j.pk]["other"]
        q = j.qbo_costs(fees_counted)
        if q:                                 # QuickBooks' figure replaces the pieces; with the Detail report it also gives its own pieces
            mat, lab, sub = (q["materials"], q["labor"], q["subs"]) if q["split"] else (0, 0, 0)
            cost = q["total"]
        contract = j.contract_total_cents
        margin = contract - cost
        pct = round(margin / contract * 100, 1) if contract else None
        d = j.completed_at if f["basis"] == "completed" else j.sold_at
        flags = []
        if contract and margin < 0:
            flags.append("loss")
        if not contract:
            flags.append("no_contract")
        if contract and not cost:
            flags.append("no_costs")
        if unapproved.get(j.pk):
            flags.append("unapproved")
        rows.append({
            "id": j.pk, "number": j.job_number or f"#{j.pk}", "customer": j.primary_contact.name, "address": j.site.address,
            "type": j.get_job_type_display(), "type_key": j.job_type, "stage": j.stage.label, "rep": j.sales_rep.name if j.sales_rep_id else "",
            "rep_id": j.sales_rep_id, "date": d, "sold": j.sold_at, "completed": j.completed_at,
            "contract": contract, "collected": collected.get(j.pk, 0), "materials": mat, "labor": lab, "hours": round(hours.get(j.pk, 0), 1), "subs": sub, "cost": cost,
            "margin": margin, "pct": pct, "unapproved": unapproved.get(j.pk, 0), "flags": flags, "qbo": j.qbo_cost_cents is not None,
        })
    keys = {
        "newest": (lambda r: (r["date"], r["id"]), True), "worst": (lambda r: (r["pct"] is None, r["pct"] if r["pct"] is not None else 0), False),
        "best": (lambda r: (r["pct"] is not None, r["pct"] if r["pct"] is not None else 0), True),
        "margin": (lambda r: r["margin"], True), "loss": (lambda r: r["margin"], False), "contract": (lambda r: r["contract"], True),
    }
    key, rev = keys[f["sort"]]
    rows.sort(key=key, reverse=rev)
    return {
        "filters": f, "rows": rows, "total": _sum(rows), "by_type": _group(rows, "type"), "by_rep": _group(rows, "rep", blank="No estimator"),
        "range": (lo, hi), "field": field, "today": today,
    }


def _sum(rows):
    priced = [r for r in rows if r["contract"]]
    contract, cost = sum(r["contract"] for r in rows), sum(r["cost"] for r in rows)
    margin = contract - cost
    base = sum(r["contract"] for r in priced)
    pm = sum(r["margin"] for r in priced)
    return {
        "jobs": len(rows), "contract": contract, "collected": sum(r["collected"] for r in rows), "materials": sum(r["materials"] for r in rows),
        "labor": sum(r["labor"] for r in rows), "hours": round(sum(r["hours"] for r in rows), 1), "subs": sum(r["subs"] for r in rows), "cost": cost, "margin": margin,
        "pct": round(pm / base * 100, 1) if base else None,                      # only jobs that have a contract total count toward the percentage
        "losses": sum(1 for r in rows if "loss" in r["flags"]), "no_costs": sum(1 for r in rows if "no_costs" in r["flags"]),
        "unapproved_jobs": sum(1 for r in rows if r["unapproved"]), "no_contract": sum(1 for r in rows if "no_contract" in r["flags"]),
    }


def _group(rows, key, blank=""):
    groups = {}
    for r in rows:
        groups.setdefault(r[key] or blank, []).append(r)
    out = [{"name": name, **_sum(rs)} for name, rs in groups.items()]
    return sorted(out, key=lambda g: -g["contract"])


def _safe(text):
    """Stop a customer name like '=SUM(...)' from running as a formula when the file is opened in Excel."""
    text = str(text or "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def as_csv(report):
    out = StringIO()
    w = csv.writer(out)
    w.writerow(["Job", "Customer", "Address", "Type", "Stage", "Estimator", "Sold", "Completed", "Contract", "Collected", "Materials",
                "In-house labor", "Subcontractors", "Total cost", "Margin", "Margin %", "Time entries not approved"])
    d = lambda c: f"{c / 100:.2f}"      # noqa: E731
    for r in report["rows"]:
        w.writerow([_safe(r["number"]), _safe(r["customer"]), _safe(r["address"]), r["type"], r["stage"], _safe(r["rep"]),
                    r["sold"].isoformat() if r["sold"] else "", r["completed"].isoformat() if r["completed"] else "",
                    d(r["contract"]), d(r["collected"]), d(r["materials"]), d(r["labor"]), d(r["subs"]), d(r["cost"]), d(r["margin"]),
                    "" if r["pct"] is None else r["pct"], r["unapproved"]])
    t = report["total"]
    w.writerow(["TOTAL", "", "", "", "", "", "", "", d(t["contract"]), d(t["collected"]), d(t["materials"]), d(t["labor"]), d(t["subs"]), d(t["cost"]),
                d(t["margin"]), "" if t["pct"] is None else t["pct"], ""])
    return out.getvalue()


def reps():
    return list(Employee.objects.filter(sold_jobs__isnull=False).distinct().order_by("name").values("id", "name"))
