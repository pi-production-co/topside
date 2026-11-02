"""
One customer link per job (r179): a calm page that gathers everything already shared with the customer on this job, so they keep one
address instead of six. Same idea as the other links: a long random token, no token means no link, turning it off or making a new one
stops the old address at once.

The portal never shares anything new. It only lists items that are already live on their own links: sent estimates, change orders that
were sent, sent invoices (with what is still owed), the project timeline, checklists that have a link, and finished inspection reports.
Drafts, voids and private notes never appear. Pure data layer (no HTML); views are in core/portal_views.py.
"""
import secrets

from django.urls import reverse
from django.utils import timezone

from . import daily_reports, estimate_share, estimates, invoice_share, invoices, timeline_share
from .models import ChangeOrder, Estimate, Inspection, Invoice, Job, JobChecklist


def find(token):
    if not token or len(token) > 64:
        return None
    return Job.objects.select_related("site", "primary_contact").filter(portal_token=token).first()


def turn_on(job):
    if not job.portal_token:
        job.portal_token = secrets.token_urlsafe(32)
        job.save(update_fields=["portal_token", "updated_at"])
    return job.portal_token


def new_token(job):
    job.portal_token = secrets.token_urlsafe(32)
    job.save(update_fields=["portal_token", "updated_at"])
    return job.portal_token


def turn_off(job):
    job.portal_token = None
    job.save(update_fields=["portal_token", "updated_at"])


def public_path(job):
    return reverse("portal_public", args=[job.portal_token]) if job.portal_token else ""


def public_url(job, request):
    path = public_path(job)
    return request.build_absolute_uri(path) if path else ""


def _estimates(job):
    """One row per estimate (or per Good/Better/Best set), only those already sent."""
    rows, seen = [], set()
    for e in Estimate.objects.filter(job=job, sent_at__isnull=False).order_by("-version", "id"):
        key = (e.version, e.tier == Estimate.Tier.SINGLE and e.pk)
        if key in seen:
            continue
        seen.add(key)
        group = estimates.group(e, e.share_only)
        state, accepted = estimate_share.state(e)
        word = {"accepted": "Accepted", "declined": "Declined", "expired": "Expired", "open": "Waiting for your answer"}[state]
        total = (accepted.accepted_total_cents or accepted.total_cents) if accepted else (group[0].total_cents if len(group) == 1 else None)
        rows.append({"title": f"Estimate {estimates.number(e)}", "word": word, "state": state, "total": total, "options": len(group) if len(group) > 1 else 0,
                     "path": reverse("estimate_public", args=[estimate_share.ensure_token(e)])})
    return rows


def _change_orders(job):
    S = ChangeOrder.Status
    rows = []
    for c in job.change_orders.filter(status__in=(S.SENT, S.APPROVED, S.DECLINED)).exclude(share_token__isnull=True).order_by("number"):
        total = c.approved_total_cents or c.total_cents if c.applied else c.total_cents
        word = {S.SENT: "Waiting for your approval", S.APPROVED: "Approved", S.DECLINED: "Declined"}[c.status]
        rows.append({"title": f"Change order {c.number}: {c.title}", "word": word, "state": "open" if c.status == S.SENT else c.status, "total": total,
                     "path": reverse("change_order_public", args=[c.share_token])})
    return rows


def _invoices(job):
    rows = []
    for inv in Invoice.objects.filter(job=job, status=Invoice.Status.SENT, sent_at__isnull=False).order_by("-sent_at", "-id"):
        bal = inv.balance_cents
        rows.append({"title": f"Invoice {invoices.number(inv)}", "word": "Paid in full" if bal <= 0 else "Balance due", "state": "paid" if bal <= 0 else "open",
                     "total": inv.total_cents, "balance": max(bal, 0), "due": inv.due_date, "path": reverse("invoice_public", args=[invoice_share.ensure_token(inv)])})
    return rows


def _checklists(job):
    return [{"title": c.name, "word": "Complete" if c.completed_at else "In progress", "state": "done" if c.completed_at else "open", "path": reverse("checklist_public", args=[c.share_token])}
            for c in JobChecklist.objects.filter(job=job, share_token__isnull=False)]


def _inspections(job):
    rows = []
    for i in Inspection.objects.filter(job=job, completed_at__isnull=False, share_token__isnull=False).order_by("-completed_at"):
        rows.append({"title": "Roof inspection report", "word": f"Completed {timezone.localtime(i.completed_at):%b} {timezone.localtime(i.completed_at).day}, {timezone.localtime(i.completed_at).year}",
                     "state": "done", "path": reverse("inspection_public", args=[i.share_token])})
    return rows


def view(job, today=None):
    """Everything the customer can open on this job right now."""
    tl = None
    if job.timeline_token:
        pv = timeline_share.public_view(job, today)
        if pv:
            tl = {"title": "Project timeline", "word": "Complete" if pv["all_done"] else f"{pv['percent']}% done", "state": "done" if pv["all_done"] else "open",
                  "path": reverse("timeline_public", args=[job.timeline_token])}
    sections = [("Estimates", _estimates(job)), ("Change orders", _change_orders(job)), ("Invoices", _invoices(job)),
                ("Schedule", [tl] if tl else []), ("Checklists", _checklists(job)), ("Inspection reports", _inspections(job))]
    sections = [(name, rows) for name, rows in sections if rows]
    updates = daily_reports.public_rows(job)
    owed = sum(r["balance"] for name, rows in sections if name == "Invoices" for r in rows)
    return {"sections": sections, "updates": updates, "count": sum(len(r) for _, r in sections) + len(updates), "owed": owed}
