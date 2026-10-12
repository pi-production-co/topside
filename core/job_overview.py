"""
The read-only overview a job opens to: who and where, the money, the days, and what happened lately.

Editing is one click away (the Edit button opens the full form). Pure data layer (no HTML) so it can be unit-tested; the page is in
core/job_overview_views.py.
"""
from django.utils import timezone

from .models import JobFile, Note, ScheduleEntry

UPCOMING_SHOWN = 6
RECENT_NOTES = 4
NOTES_MAX = 60
THUMBS = 6
DONE_STATUSES = {"done", "rained_out", "cancelled"}


def _who(v):
    names = [e.name for e in v.employees.all()]
    if v.assigned_crew_id:
        names.insert(0, v.assigned_crew.name)
    if v.assigned_subcontractor_id:
        names.insert(0, v.assigned_subcontractor.company)
    return ", ".join(names)


def build(job, now=None):
    """Everything the overview shows, as plain values."""
    now = now or timezone.now()
    summary = job.cost_summary()
    invoices = []
    for inv in job.invoices.exclude(status="void").prefetch_related("lines", "payments").order_by("created_at"):
        total, paid = inv.total_cents, inv.paid_cents
        invoices.append({"inv": inv, "total": total, "paid": paid, "balance": total - paid, "total_dollars": f"{total / 100:,.2f}",
                         "paid_dollars": f"{paid / 100:,.2f}", "balance_dollars": f"{(total - paid) / 100:,.2f}"})
    invoiced = sum(i["total"] for i in invoices)

    estimates = [{"est": e, "total_dollars": f"{e.total_cents / 100:,.2f}"} for e in job.estimates.prefetch_related("lines").order_by("version", "tier")]
    next_version = max([e["est"].version for e in estimates], default=0) + 1

    visits = list(ScheduleEntry.objects.filter(job=job).select_related("assigned_crew", "assigned_subcontractor").prefetch_related("employees", "work_items").order_by("starts_at", "pk"))
    rows = []
    for n, v in enumerate(visits, 1):
        rows.append({"n": n, "visit": v, "who": _who(v), "ref": v.hcp_ref, "upcoming": v.status not in DONE_STATUSES and v.ends_at >= now,
                     "items": [{"text": i.text, "done": i.done} for i in v.work_items.all()]})
    upcoming = [r for r in rows if r["upcoming"]]
    earlier = [r for r in rows if not r["upcoming"]]

    notes_all = list(Note.objects.filter(job=job).select_related("author").order_by("-pinned", "-created_at")[:NOTES_MAX])
    photos = JobFile.objects.filter(job=job, kind="photo")
    thumbs = list(photos.exclude(thumb="").order_by("-taken_at", "-pk")[:THUMBS])
    hours = sum(float(t.hours) for t in job.time_entries.exclude(clock_out=None))

    counts = {"estimates": job.estimates.count(), "invoices": len(invoices), "material_orders": job.material_orders.count(), "time_entries": job.time_entries.count(),
              "sub_work_orders": job.sub_work_orders.count(), "files": job.files.count(), "notes": job.notes.count(), "visits": len(visits)}
    return {
        "money": {"contract": job.contract_total_cents, "invoiced": invoiced, "collected": summary["collected_cents"], "to_collect": job.contract_total_cents - summary["collected_cents"],
                  "cost": summary["total_cost_cents"], "margin": summary["margin_cents"], "margin_pct": summary["margin_pct"], "unapproved": summary["unapproved_time_entries"],
                  "split": summary["qbo_split"] if summary["qbo_split"] and summary["qbo_split"]["split"] else None},
        "estimates": estimates, "next_estimate_version": next_version, "invoices": invoices, "upcoming": upcoming[:UPCOMING_SHOWN], "more_upcoming": max(0, len(upcoming) - UPCOMING_SHOWN), "earlier": earlier,
        "notes_recent": notes_all[:RECENT_NOTES], "notes_all": notes_all, "photo_count": photos.count(), "thumbs": thumbs, "hours": round(hours, 1), "counts": counts,
    }
