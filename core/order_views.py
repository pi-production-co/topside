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


# ---- one purchase order: receive deliveries, email the supplier (r177, rules in core/order_flow.py) ----------------
def order_page(request, pk):
    from . import order_flow as flow, estimates
    order = get_object_or_404(MaterialOrder.objects.select_related("job__primary_contact", "job__site", "supplier"), pk=pk)
    if not ml_rules.can_see_orders(request.user):
        raise PermissionDenied
    can = ml_rules.can_change_orders(request.user)
    job = order.job
    rows = flow.line_rows(order)
    ctx = {
        **admin.site.each_context(request), "title": f"Purchase order {order.po_number or order.pk}", "order": order, "job": job, "job_label": myday.job_label(job),
        "rows": rows, "can_change": can, "receipts": list(order.receipts.prefetch_related("lines__order_line").select_related("user")),
        "can_receive": can and order.status in flow.RECEIVABLE and any(r["left"] > 0 for r in rows), "lines_left": sum(1 for r in rows if r["left"] > 0),
        "email_ready": estimates.email_ready(), "to": flow.default_to(order), "subject": flow.default_subject(order, request), "message": flow.default_message(order, request),
        "action_url": reverse("order_action", args=[order.pk]), "print_url": reverse("order_print", args=[order.pk]), "materials_url": reverse("material_page", args=[job.pk]),
        "job_url": reverse("job_overview", args=[job.pk]), "today": timezone.localdate(), "supplier_url": reverse("admin:core_supplier_change", args=[order.supplier_id]),
    }
    return render(request, "core/order_page.html", ctx)


@require_POST
def order_action(request, pk):
    from . import order_flow as flow
    order = get_object_or_404(MaterialOrder.objects.select_related("job", "supplier"), pk=pk)
    if not ml_rules.can_change_orders(request.user):
        raise PermissionDenied
    post, act = request.POST, request.POST.get("act", "")
    back = HttpResponseRedirect(reverse("order_page", args=[order.pk]))
    label = f"purchase order {order.po_number or order.pk}"
    try:
        if act == "receive":
            qty = {int(k[4:]): flow.parse_qty(v) for k, v in post.items() if k.startswith("qty_") and k[4:].isdigit()}
            raw_rest = (post.get("rest_date") or "").strip()
            try:
                rest = datetime.date.fromisoformat(raw_rest) if raw_rest else None
                on = datetime.date.fromisoformat(post["received_on"]) if post.get("received_on") else None
            except ValueError:
                raise flow.OrderFlowError("A date was not understood. Use the date picker.")
            receipt = flow.receive(order, qty, request.user, post.get("note", ""), rest, on)
            order.refresh_from_db()
            _log(request, order.job, f"Recorded a delivery on {label} ({order.get_status_display().lower()}).")
            messages.success(request, "Delivery recorded. The order is now fully delivered." if order.status == "delivered" else "Delivery recorded. The order is partly delivered; the rest is still open.")
        elif act == "receive_all":
            flow.receive_all(order, request.user, post.get("note", ""))
            _log(request, order.job, f"Recorded everything arrived on {label}.")
            messages.success(request, "Everything left on the order is recorded as delivered.")
        elif act == "undo":
            flow.undo_last(order)
            _log(request, order.job, f"Undid the last delivery on {label}.")
            messages.success(request, "The last delivery was taken back.")
        elif act == "email":
            placed = flow.send_email(order, post.get("to", ""), post.get("subject", ""), post.get("message", ""), request.user, post.get("mark_placed") == "1", request)
            _log(request, order.job, f"Emailed {label} to {post.get('to', '').strip()}.")
            messages.success(request, f"Emailed to {post.get('to', '').strip()}." + (" The order is now marked placed." if placed else ""))
        else:
            messages.error(request, "That button was not understood.")
    except flow.OrderFlowError as exc:
        messages.error(request, str(exc))
    return back
