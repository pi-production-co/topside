"""Progress billing pages: set up the schedule of values and retainage, and make the next application for payment (rules in core/pay_apps.py)."""
import json

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import invoice_new, paper, pay_apps
from .models import Invoice, Job


def _dollars(cents):
    return f"{cents / 100:,.2f}"


def _job(request, pk):
    if not request.user.has_perm("core.add_invoice"):
        raise PermissionDenied
    return get_object_or_404(Job.objects.select_related("site", "primary_contact"), pk=pk)


def _back(job, request):
    return reverse("job_overview", args=[job.pk]) if request.user.has_perm("core.view_job") else ""


@never_cache
def progress_setup(request, pk):
    job = _job(request, pk)
    billed = pay_apps.is_billed(job)
    existing = [{"description": s.description, "amount": _dollars(s.scheduled_cents)} for s in job.sov_lines.filter(change_order=False)]
    rows = existing or [{"description": s["description"], "amount": _dollars(s["scheduled_cents"]) if s["scheduled_cents"] else ""} for s in pay_apps.suggest_items(job)]
    form = {"retainage": format(job.retainage_pct.normalize(), "f"), "rows": rows, "change_rows": []}
    error = ""
    if request.method == "POST":
        form["retainage"] = request.POST.get("retainage", "")
        if not billed:
            form["rows"] = [{"description": d, "amount": a} for d, a in zip(request.POST.getlist("desc"), request.POST.getlist("amount"))]
        form["change_rows"] = [{"description": d, "amount": a} for d, a in zip(request.POST.getlist("co_desc"), request.POST.getlist("co_amount"))]
        try:
            pct = pay_apps.parse_pct(form["retainage"])
            original = None if billed else pay_apps.parse_items(request.POST.getlist("desc"), request.POST.getlist("amount"))
            cos = pay_apps.parse_items(request.POST.getlist("co_desc"), request.POST.getlist("co_amount"), "change order")
            pay_apps.save_setup(job, pct, original, cos)
        except pay_apps.PayAppError as exc:
            error = str(exc)
        else:
            admin.site._registry[Job].log_change(request, job, "Progress billing set up (schedule of values and retainage saved).")
            messages.success(request, "Progress billing is set up. Now make the first application for payment.")
            return HttpResponseRedirect(reverse("pay_app_new", args=[job.pk]))
    total = sum(s.scheduled_cents for s in job.sov_lines.all())
    ctx = {**admin.site.each_context(request), "title": "Progress billing", "job": job, "form": form, "error": error, "billed": billed,
           "change_orders": [{"description": s.description, "amount": _dollars(s.scheduled_cents)} for s in job.sov_lines.filter(change_order=True)],
           "contract": _dollars(job.contract_total_cents or 0), "sov_total": _dollars(total), "mismatch": bool(total and total != (job.contract_total_cents or 0)),
           "from_estimate": bool(pay_apps.accepted_estimate(job)) and not existing, "job_url": _back(job, request),
           "paper": {"letterhead": paper.letterhead(request)}}
    return render(request, "core/progress_setup.html", ctx)


@never_cache
def pay_app_new(request, pk):
    job = _job(request, pk)
    if not pay_apps.is_set_up(job):
        return HttpResponseRedirect(reverse("progress_setup", args=[job.pk]))
    return _application_form(request, job, None)


@never_cache
def pay_app_edit(request, pk):
    """Change a draft application in place."""
    inv = get_object_or_404(Invoice.objects.select_related("job__site", "job__primary_contact"), pk=pk)
    if not request.user.has_perm("core.change_invoice"):
        raise PermissionDenied
    if not pay_apps.can_edit(inv):
        messages.error(request, "Only a draft application can be changed. This one has been sent; void it and make a new one.")
        return HttpResponseRedirect(reverse("invoice_print", args=[inv.pk]))
    return _application_form(request, inv.job, inv)


def _application_form(request, job, editing):
    draft = None if editing else pay_apps.draft_application(job)
    rows = pay_apps.starting_rows(job, editing)
    saved = pay_apps.current_claims(editing) if editing else {}
    data = editing.app_data if editing else None
    form = {"period_to": (editing.period_to.isoformat() if editing and editing.period_to else invoice_new.timezone.localdate().isoformat()),
            "due": (editing.due_date.isoformat() if editing and editing.due_date else "") if editing else invoice_new.default_due().isoformat(),
            "release": bool(data and data.get("released")), "values": {}}
    for sid, (work, stored) in saved.items():
        form["values"][f"work_{sid}"] = _dollars(work) if work else ""
        form["values"][f"stored_{sid}"] = _dollars(stored) if stored else ""
    error = ""
    if request.method == "POST" and not draft:
        form.update({"period_to": request.POST.get("period_to", ""), "due": request.POST.get("due", ""), "release": request.POST.get("release") == "1",
                     "values": {k: v for k, v in request.POST.items() if k.startswith(("work_", "stored_"))}})
        try:
            period = invoice_new.parse_due(form["period_to"])
            if not period:
                raise pay_apps.PayAppError("Enter the date the work is completed through.")
            claims, due = pay_apps.parse_claims(job, request.POST), invoice_new.parse_due(form["due"])
            if editing:
                inv = pay_apps.update(editing, claims, form["release"], period, due)
            else:
                inv = pay_apps.create(job, claims, form["release"], period, due)
        except (pay_apps.PayAppError, invoice_new.InvoiceFormError) as exc:
            error = str(exc)
        else:
            if editing:
                admin.site._registry[Invoice].log_change(request, inv, f"Application for payment No. {inv.application_no} changed.")
                messages.success(request, f"Application No. {inv.application_no} updated.")
            else:
                admin.site._registry[Invoice].log_addition(request, inv, f"Application for payment No. {inv.application_no} made.")
                messages.success(request, f"Application No. {inv.application_no} saved as a draft. Check it, then make the customer link live or email it.")
            return HttpResponseRedirect(reverse("invoice_print", args=[inv.pk]))
    for r in rows:
        r["scheduled_fmt"], r["previous_fmt"] = _dollars(r["scheduled"]), _dollars(r["previous"])
        r["work_value"] = form["values"].get(f"work_{r['id']}", "")
        r["stored_value"] = form["values"].get(f"stored_{r['id']}", _dollars(r["stored"]) if r["stored"] and not editing else "")
    previous_certs = sum(i.subtotal_cents for i in pay_apps.applications(job, editing))
    ctx = {**admin.site.each_context(request), "title": "Edit application for payment" if editing else "New application for payment", "job": job, "rows": rows, "form": form,
           "error": error, "draft": draft, "editing": editing, "number": editing.application_no if editing else pay_apps.next_number(job), "retainage": format(job.retainage_pct.normalize(), "f"),
           "previous_certs": previous_certs, "setup_url": reverse("progress_setup", args=[job.pk]), "job_url": _back(job, request),
           "back_url": reverse("invoice_print", args=[editing.pk]) if editing else "",
           "paper": {"letterhead": paper.letterhead(request), "contract": _dollars(job.contract_total_cents or 0)},
           "money": json.dumps({"retainage": float(job.retainage_pct), "previous_certs": previous_certs,
                                "rows": [{"id": r["id"], "scheduled": r["scheduled"], "previous": r["previous"]} for r in rows]})}
    return render(request, "core/pay_app_new.html", ctx)
