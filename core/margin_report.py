"""
Pre-sale vs post-sale margin: the margin we quoted when the customer said yes, against what the job really made.

Sold margin comes from the accepted estimate (its price less the line costs saved on it at quote time, before tax).
Final margin is the job's real result from the Job profit report (same cost rules, QuickBooks figures included).
The gap in points shows where jobs slip: negative means the job made less than we expected when we sold it.
Pure data layer so it can be tested.
"""
import csv
from io import StringIO

from . import profit
from .models import Estimate

SCOPES = (("finished", "Finished jobs only"), ("all", "All sold jobs (costs may be partial)"))
SORTS = (("newest", "Newest first"), ("slip", "Biggest slip (points) first"), ("slip_money", "Biggest slip ($) first"),
         ("beat", "Beat the quote first"), ("contract", "Biggest contract"))


def clean(params):
    get = params.get
    f = profit.clean({"basis": "sold", "period": get("period") or "ytd", "type": get("type", ""), "rep": get("rep", ""), "q": get("q", "")})
    f["scope"] = get("scope") if get("scope") in dict(SCOPES) else "finished"
    f["sort"] = get("sort") if get("sort") in dict(SORTS) else "newest"
    return f


def _sold_quote(estimates):
    """The accepted estimate (latest version; the biggest option if several) -> (price, cost) before tax, or None."""
    accepted = [e for e in estimates if e.status == Estimate.Status.ACCEPTED]
    if not accepted:
        return None
    top = max(e.version for e in accepted)
    e = max((e for e in accepted if e.version == top), key=lambda e: e.subtotal_cents)
    return e.subtotal_cents, e.cost_cents


def build(params, today=None):
    f = clean(params)
    base = profit.build({"basis": "sold", "period": f["period"], "type": f["type"], "rep": f["rep"] or "", "q": f["q"]}, today)
    by_job = {}
    for e in Estimate.objects.filter(job_id__in=[r["id"] for r in base["rows"]]).prefetch_related("lines"):
        by_job.setdefault(e.job_id, []).append(e)
    rows = []
    for r in base["rows"]:
        finished = bool(r["completed"])
        if f["scope"] == "finished" and not finished:
            continue
        quote = _sold_quote(by_job.get(r["id"], []))
        sold_price = sold_cost = sold_margin = sold_pct = None
        flags = list(r["flags"])
        if quote is None:
            flags.append("no_estimate")
        else:
            sold_price, sold_cost = quote
            if not sold_cost:
                flags.append("no_est_cost")
            else:
                sold_margin = sold_price - sold_cost
                sold_pct = round(sold_margin / sold_price * 100, 1) if sold_price else None
        comparable = sold_pct is not None and r["pct"] is not None and "no_costs" not in r["flags"]
        rows.append({**r, "finished": finished, "sold_price": sold_price, "sold_cost": sold_cost, "sold_margin": sold_margin,
                     "sold_pct": sold_pct, "comparable": comparable, "flags": flags,
                     "gap_pts": round(r["pct"] - sold_pct, 1) if comparable else None,
                     "gap_money": r["margin"] - sold_margin if comparable else None,
                     "drift": (r["contract"] - sold_price) if sold_price is not None and r["contract"] else None})
    big = lambda v: (v is None, v if v is not None else 0)      # noqa: E731
    keys = {
        "newest": (lambda r: (r["date"], r["id"]), True), "slip": (lambda r: big(r["gap_pts"]), False),
        "slip_money": (lambda r: big(r["gap_money"]), False), "beat": (lambda r: (r["gap_pts"] is not None, r["gap_pts"] or 0), True),
        "contract": (lambda r: r["contract"], True),
    }
    key, rev = keys[f["sort"]]
    rows.sort(key=key, reverse=rev)
    return {"filters": f, "rows": rows, "total": _sum(rows), "by_type": _group(rows, "type"), "by_rep": _group(rows, "rep", "No estimator"),
            "range": base["range"], "today": base["today"]}


def _sum(rows):
    comp = [r for r in rows if r["comparable"]]
    sp, sm = sum(r["sold_price"] for r in comp), sum(r["sold_margin"] for r in comp)
    fp, fm = sum(r["contract"] for r in comp), sum(r["margin"] for r in comp)
    sold_pct = round(sm / sp * 100, 1) if sp else None
    final_pct = round(fm / fp * 100, 1) if fp else None
    return {
        "jobs": len(rows), "compared": len(comp), "sold_price": sp, "sold_margin": sm, "sold_pct": sold_pct,
        "final_price": fp, "final_margin": fm, "final_pct": final_pct,
        "gap_pts": round(final_pct - sold_pct, 1) if sold_pct is not None and final_pct is not None else None,
        "gap_money": fm - sm, "slipped": sum(1 for r in comp if r["gap_pts"] < 0), "beat": sum(1 for r in comp if r["gap_pts"] >= 0),
        "no_estimate": sum(1 for r in rows if "no_estimate" in r["flags"]),
        "no_est_cost": sum(1 for r in rows if "no_est_cost" in r["flags"]),
        "no_costs": sum(1 for r in rows if "no_costs" in r["flags"]),
    }


def _group(rows, key, blank=""):
    groups = {}
    for r in rows:
        groups.setdefault(r[key] or blank, []).append(r)
    return sorted(({"name": n, **_sum(rs)} for n, rs in groups.items()), key=lambda g: g["name"])


def as_csv(report):
    out = StringIO()
    w = csv.writer(out)
    w.writerow(["Job", "Customer", "Type", "Estimator", "Sold", "Completed", "Quoted price", "Quoted cost", "Quoted margin", "Quoted margin %",
                "Contract now", "Actual cost", "Actual margin", "Actual margin %", "Gap (points)", "Gap ($)", "Notes"])
    d = lambda c: "" if c is None else f"{c / 100:.2f}"      # noqa: E731
    p = lambda v: "" if v is None else v      # noqa: E731
    names = {"no_estimate": "No accepted estimate", "no_est_cost": "Estimate has no costs", "no_costs": "No job costs yet", "loss": "Loss", "no_contract": "No contract total"}
    for r in report["rows"]:
        w.writerow([profit._safe(r["number"]), profit._safe(r["customer"]), r["type"], profit._safe(r["rep"]),
                    r["sold"].isoformat() if r["sold"] else "", r["completed"].isoformat() if r["completed"] else "",
                    d(r["sold_price"]), d(r["sold_cost"]), d(r["sold_margin"]), p(r["sold_pct"]), d(r["contract"]), d(r["cost"]), d(r["margin"]),
                    p(r["pct"]), p(r["gap_pts"]), d(r["gap_money"]), "; ".join(names[x] for x in r["flags"] if x in names)])
    t = report["total"]
    w.writerow(["TOTAL (jobs with both figures)", "", "", "", "", "", d(t["sold_price"]), "", d(t["sold_margin"]), p(t["sold_pct"]), d(t["final_price"]), "",
                d(t["final_margin"]), p(t["final_pct"]), p(t["gap_pts"]), d(t["gap_money"]), ""])
    return out.getvalue()
