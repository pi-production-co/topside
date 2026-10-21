"""Purchase orders made from a job's material list: make one, move it along, print it (rules in core/material_lists.py)."""
import datetime

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import branding, material_lists as ml_rules, myday
from .material_views import _address, _log
from .models import Job, MaterialOrder, Supplier


def order_new(request, job_pk):
    job = get_object_or_404(Job.objects.select_related("primary_contact"), pk=job_pk)
    if not ml_rules.can_order(request.user):
        raise PermissionDenied
    ml = ml_rules.get_list(job)
    back = reverse("material_page", args=[job.pk])
    if ml is None or not ml_rules.unordered(ml):
        messages.error(request, "Every line on this list is already on a purchase order." if ml else "Make a material list first.")
        return HttpResponseRedirect(back)
    if request.method == "POST":
        ids = {int(x) for x in request.POST.getlist("item") if x.isdigit()}
        supplier = Supplier.objects.filter(pk=request.POST.get("supplier") or 0).first()
        raw = (request.POST.get("delivery_date") or "").strip()
        try:
            day = datetime.date.fromisoformat(raw) if raw else None
        except ValueError:
            messages.error(request, "The delivery date was not understood. Use the date picker or year-month-day.")
        else:
            try:
                order = ml_rules.create_order(job, supplier, ids, day, request.POST.get("delivery_window", ""), request.user)
            except ml_rules.MaterialListError as exc:
                messages.error(request, str(exc))
            else:
                _log(request, job, f"Made purchase order {order.po_number} to {supplier.name} from the material list.")
                messages.success(request, f"Purchase order {order.po_number} to {supplier.name} is ready. It is a draft until you mark it placed.")
                return HttpResponseRedirect(back)
    ctx = {**admin.site.each_context(request), "title": "New purchase order", "job": job, "job_label": myday.job_label(job), "address": _address(job),
           "rows": [r for r in ml_rules.rows(ml) if not r["po"]], "suppliers": Supplier.objects.order_by("name"), "back_url": back,
           "post": request.POST, "action": reverse("order_new", args=[job.pk]), "add_supplier_url": reverse("admin:core_supplier_add")}
    return render(request, "core/order_new.html", ctx)


@require_POST
def order_status(request, pk):
    order = get_object_or_404(MaterialOrder.objects.select_related("job"), pk=pk)
    if not ml_rules.can_change_orders(request.user):
        raise PermissionDenied
    try:
        ml_rules.set_status(order, request.POST.get("status", ""), request.user)
    except ml_rules.MaterialListError as exc:
        messages.error(request, str(exc))
    else:
        _log(request, order.job, f"Purchase order {order.po_number or order.pk} marked {order.get_status_display().lower()}.")
        messages.success(request, f"Purchase order {order.po_number} is now {order.get_status_display().lower()}.")
    return HttpResponseRedirect(reverse("material_page", args=[order.job_id]))


@never_cache
def order_print(request, pk):
    order = get_object_or_404(MaterialOrder.objects.select_related("job__primary_contact", "supplier"), pk=pk)
    if not ml_rules.can_see_orders(request.user):
        raise PermissionDenied
    job = order.job
    ml = ml_rules.get_list(job)
    today = timezone.localdate()
    d = order.delivery_date
    return render(request, "core/order_print.html", {
        "company": branding.site_title(request), "order": order, "job": job, "job_label": myday.job_label(job), "lines": list(order.lines.all()),
        "ship_to": order.delivery_address_override or _address(job), "ml": ml, "customer": job.primary_contact.name,
        "date_line": f"{today:%B} {today.day}, {today.year}",
        "deliver_line": (f"{d:%A, %B} {d.day}, {d.year}" + (f", {order.delivery_window}" if order.delivery_window else "")) if d else order.delivery_window,
        "back_url": reverse("material_page", args=[job.pk]),
    })


# ---- subcontractor purchase orders -----------------------------------------------
def sub_po(request, pk):
    """The printed purchase order for a subcontractor's work on a job. The first time it is opened it takes the next PO number."""
    from .models import SubWorkOrder
    from . import po_numbers
    wo = get_object_or_404(SubWorkOrder.objects.select_related("job__primary_contact", "job__project_manager", "subcontractor"), pk=pk)
    u = request.user
    if not (u.has_perm("core.view_subworkorder") or u.has_perm("core.change_subworkorder")):
        raise PermissionDenied
    if not wo.po_number:
        if not u.has_perm("core.change_subworkorder"):
            raise PermissionDenied
        wo.po_number = po_numbers.claim()
        wo.save(update_fields=["po_number", "updated_at"])
        _log(request, wo.job, f"Made subcontractor purchase order {wo.po_number} to {wo.subcontractor.company}.")
    job = wo.job
    today = timezone.localdate()
    total = wo.po_total_cents if wo.po_total_cents is not None else wo.agreed_total_cents
    brand = branding.current()
    return render(request, "core/sub_po_print.html", {
        "company": branding.site_title(request), "brand": brand, "wo": wo, "job": job, "customer": job.primary_contact.name,
        "ship_to": _address(job), "date_line": f"{today.month}/{today.day}/{today.year}", "total": f"{total / 100:,.2f}",
        "breakdown": [ln for ln in wo.po_breakdown.splitlines() if ln.strip()], "notes": wo.po_notes.strip(),
        "pm": job.project_manager.name if job.project_manager_id else "",
        "terms": [ln for ln in brand.sub_po_terms.splitlines() if ln.strip()],
        "back_url": reverse("admin:core_subworkorder_change", args=[wo.pk]),
    })
