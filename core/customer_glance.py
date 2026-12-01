"""
The top of the customer page (r375): the summary strip and the "Needs attention" list, in the same style as the job page (core/job_page.py).

Nothing new is decided here; every line comes from rules Topside already has:
  * money is the page's own figures (core/customers.py build_customer), and "overdue" is an unpaid invoice past its due date, as the invoice pages say it;
  * each open job's trouble is job_status.health() for that job (its hold, too long in a stage, overdue tasks, material and phase flags),
    the same sentences the job page and the pipeline board show; material flags only for a login that may see materials (as on the job page);
  * the next visit is the first upcoming visit the page already lists, and the last contact is the newest logged message or call.
No HTML in here.
"""
from django.urls import reverse
from django.utils import timezone

from . import job_page, job_status
from .customers import CLOSED_STAGE_KEYS


def _money(cents):
    return f"${cents / 100:,.2f}"


def _day(d):
    return f"{d:%b} {d.day}"


def summary(data, user):
    """{'open_jobs': [job], 'people': [(name, role)], 'visit', 'balance', 'overdue', 'last_contact'} for the strip under the name."""
    jobs = [j for j in data["jobs"] if j.stage.key not in CLOSED_STAGE_KEYS]
    people, seen = [], set()
    for j in jobs:
        for emp, role in ((j.project_manager, "project manager"), (j.sales_rep, "estimator")):
            if emp is not None and (emp.pk, role) not in seen:
                seen.add((emp.pk, role))
                people.append((emp.name, role))
    today = timezone.localdate()
    overdue = [r for r in data["invoice_rows"] if r["balance"] > 0 and r["inv"].due_date and r["inv"].due_date < today]
    return {"open_jobs": jobs, "people": people, "visit": data["upcoming"][0] if data["upcoming"] else None,
            "balance": data["tiles"]["balance"], "overdue": len(overdue), "last_contact": data["comms"][0] if data["comms"] else None}


def attention(data, user, *, can_see_invoices, today=None):
    """[{'key', 'tone', 'label', 'meta', 'context', 'links', 'action'}] in the job page's shape, most pressing first."""
    today = today or timezone.localdate()
    items = []
    unpaid = [r for r in data["invoice_rows"] if r["balance"] > 0]
    overdue = [r for r in unpaid if r["inv"].due_date and r["inv"].due_date < today]
    money_action = {"text": "See invoices", "url": "#invoices-card"} if can_see_invoices else None
    if overdue:
        worst = max((today - r["inv"].due_date).days for r in overdue)
        items.append({"key": "overdue", "tone": "bad", "label": "Invoice overdue" if len(overdue) == 1 else f"{len(overdue)} invoices overdue",
                      "meta": f"{_money(sum(r['balance'] for r in overdue))} · {'up to ' if len(overdue) > 1 else ''}{worst} day{'s' if worst != 1 else ''} late",
                      "context": [], "action": money_action,
                      "links": [{"text": f"{r['job'].job_number or 'Job'} {r['inv'].get_kind_display().lower()}: {_money(r['balance'])}, due {_day(r['inv'].due_date)}",
                                 "url": reverse("invoice_print", args=[r["inv"].pk]) if can_see_invoices else ""} for r in overdue]})
    elif unpaid:
        items.append({"key": "balance", "tone": "warn", "label": "Balance outstanding", "meta": _money(data["tiles"]["balance"]),
                      "context": ["Not past due yet."], "links": [], "action": money_action})
    for j in data["jobs"]:
        if j.stage.key in CLOSED_STAGE_KEYS:
            continue
        h = job_status.health(j, today, mat_flags=None if job_page.may_see_materials(user, j) else [])
        if h["state"] in ("ok", "closed"):
            continue
        num = j.job_number or "Job"
        state = {"waiting": "Waiting", "late": "Needs attention", "stalled": "Stuck"}[h["state"]]
        reasons = h["reasons"]
        items.append({"key": f"job-{j.pk}", "tone": "bad" if h["state"] == "late" else "warn",
                      "label": f"{num}: {reasons[0]}" if reasons else f"{num}: {state}", "meta": j.stage.label, "context": reasons[1:], "links": [],
                      "action": {"text": "Open job", "url": reverse("job_overview", args=[j.pk])}})
    items.sort(key=lambda i: 0 if i["tone"] == "bad" else 1)
    return items
