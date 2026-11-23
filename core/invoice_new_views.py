"""The New invoice page, opened from a job (rules in core/invoice_new.py)."""
import json
from urllib.parse import urlencode

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Max, Q
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import invoice_new as new
from . import pay_apps
from .models import Contact, Invoice, Job


def _dollars(cents):
    return f"{cents / 100:,.2f}"


@never_cache
def invoice_pick_job(request):
    """Add an invoice from the all-invoices list: find the job first (invoices are always started from a job)."""
    if not request.user.has_perm("core.add_invoice"):
        raise PermissionDenied
    q = (request.GET.get("q") or "").strip()
    jobs = Job.objects.select_related("site", "primary_contact").order_by("-created_at")
    if q:
        jobs = jobs.filter(Q(job_number__icontains=q) | Q(site__address__icontains=q) | Q(primary_contact__name__icontains=q))
    rows = [{"job": j, "url": reverse("invoice_new", args=[j.pk])} for j in jobs[:30]]
    ctx = {**admin.site.each_context(request), "title": "Add an invoice", "q": q, "rows": rows, "more": jobs.count() > 30}
    return render(request, "core/invoice_pick_job.html", ctx)


@never_cache
def invoice_new(request, job_pk):
    if not request.user.has_perm("core.add_invoice"):
        raise PermissionDenied
    job = get_object_or_404(Job.objects.select_related("site", "primary_contact"), pk=job_pk)
    fig = new.figures(job)
    kind = request.GET.get("kind") if request.GET.get("kind") in dict(Invoice.Kind.choices) else new.default_kind(job)
    form = {"kind": kind, "tax": "", "due": new.default_due().isoformat(), "rows": [{"description": s["description"], "qty": s["qty"], "price": _dollars(s["unit_cents"]) if s["unit_cents"] else ""} for s in new.suggest(job, kind)]}
    error = ""
    if request.method == "POST":
        form = {"kind": request.POST.get("kind", kind), "tax": request.POST.get("tax", ""), "due": request.POST.get("due", ""),
                "rows": [{"description": d, "qty": q, "price": p} for d, q, p in zip(request.POST.getlist("desc"), request.POST.getlist("qty"), request.POST.getlist("price"))]}
        try:
            lines = new.parse_lines(request.POST.getlist("desc"), request.POST.getlist("qty"), request.POST.getlist("price"))
            inv = new.create(job, form["kind"], lines, new.parse_due(form["due"]), new.parse_tax(form["tax"]))
        except new.InvoiceFormError as exc:
            error = str(exc)
        else:
            admin.site._registry[Invoice].log_addition(request, inv, "Created from the job's New invoice page.")
            messages.success(request, "Draft invoice saved. Check it, then make the customer link live or email it.")
            return HttpResponseRedirect(reverse("invoice_print", args=[inv.pk]))
    suggestions = {k: [{"description": s["description"], "qty": s["qty"], "price": _dollars(s["unit_cents"]) if s["unit_cents"] else ""} for s in v] for k, v in new.all_suggestions(job).items()}
    ctx = {**admin.site.each_context(request), "title": "New invoice", "job": job, "form": form, "error": error, "kinds": Invoice.Kind.choices,
           "hints": json.dumps(new.HINTS), "suggestions": json.dumps(suggestions), "contract": _dollars(fig["contract"]), "invoiced": _dollars(fig["invoiced"]),
           "left": _dollars(fig["left"]), "deposit_pct": new.DEFAULT_DEPOSIT_PCT, "contract_cents": fig["contract"], "progress_ready": pay_apps.is_set_up(job),
           "job_url": reverse("job_overview", args=[job.pk]) if request.user.has_perm("core.view_job") else ""}
    return render(request, "core/invoice_new.html", ctx)


@never_cache
def estimate_pick_job(request):
    """Create new > Create estimate: find the job first (an estimate always belongs to a job), then open the estimate form for it.
    Customer page > Create estimate, for a customer with several jobs, passes customer=<their id> so this only ever offers that
    customer's own jobs (never falls back to the global list, even if the id turns out to be invalid or gone)."""
    if not request.user.has_perm("core.add_estimate"):
        raise PermissionDenied
    q = (request.GET.get("q") or "").strip()
    customer_id = (request.GET.get("customer") or "").strip()
    customer = None
    customer_error = ""
    jobs = Job.objects.select_related("site", "primary_contact").order_by("-created_at")
    if customer_id:
        try:
            customer = Contact.objects.get(pk=customer_id)
        except (Contact.DoesNotExist, ValueError, TypeError):
            customer_error = "That customer could not be found."
            jobs = Job.objects.none()
        else:
            jobs = jobs.filter(primary_contact=customer)
    if q:
        jobs = jobs.filter(Q(job_number__icontains=q) | Q(site__address__icontains=q) | Q(primary_contact__name__icontains=q))
    rows = []
    for j in jobs.annotate(last_version=Max("estimates__version"))[:30]:            # one query for the 30 jobs, not one more for each
        last = j.last_version or 0
        url = reverse("admin:core_estimate_add") + f"?job={j.pk}&version={last + 1}"
        rows.append({"job": j, "url": url})
    title = f"Add an estimate for {customer.name}" if customer else "Add an estimate"
    ctx = {**admin.site.each_context(request), "title": title, "q": q, "rows": rows, "more": jobs.count() > 30,
           "customer": customer, "customer_error": customer_error}
    return render(request, "core/estimate_pick_job.html", ctx)


@never_cache
def visit_pick_job(request):
    """Customer page > Schedule a visit, for a customer with several jobs: find the job, then open the visit form for it."""
    if not request.user.has_perm("core.add_scheduleentry"):
        raise PermissionDenied
    q = (request.GET.get("q") or "").strip()
    jobs = Job.objects.select_related("site", "primary_contact").order_by("-created_at")
    if q:
        jobs = jobs.filter(Q(job_number__icontains=q) | Q(site__address__icontains=q) | Q(primary_contact__name__icontains=q))
    keep = {k: request.GET[k] for k in ("day", "at", "assigned_crew", "employees") if request.GET.get(k)}     # the day clicked on the availability strip
    rows = [{"job": j, "url": reverse("admin:core_scheduleentry_add") + "?" + urlencode({"job": j.pk, **keep})} for j in jobs[:30]]
    ctx = {**admin.site.each_context(request), "title": "Schedule a visit", "q": q, "rows": rows, "more": jobs.count() > 30}
    return render(request, "core/visit_pick_job.html", ctx)
