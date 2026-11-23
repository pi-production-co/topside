"""The Deliveries page and its quick actions (rules in core/deliveries.py)."""
import datetime

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import deliveries, material_lists as ml_rules
from .material_views import _log
from .models import MaterialOrder


def _back(request, default):
    nxt = request.POST.get("next", "")
    return HttpResponseRedirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else default)


def deliveries_page(request):
    if not deliveries.may_see(request.user):
        raise PermissionDenied
    data = deliveries.board()
    total = sum(len(rows) for _, _, rows in data["groups"]) + len(data["need_order"])
    for r in data["need_order"]:
        r["material_url"] = reverse("material_page", args=[r["job"].pk]) if ml_rules.can_view(request.user, r["job"]) else ""
    return render(request, "core/deliveries.html", {
        **admin.site.each_context(request), "title": "Deliveries", "groups": data["groups"], "need_order": data["need_order"], "open_count": data["open"], "total": total,
        "can_change": deliveries.may_change(request.user), "today": timezone.localdate(), "next": reverse("deliveries"),
    })


@require_POST
def order_delivered(request, pk):
    if not deliveries.may_change(request.user):
        raise PermissionDenied
    order = get_object_or_404(MaterialOrder.objects.select_related("job", "supplier"), pk=pk)
    try:
        if request.POST.get("undo"):
            deliveries.undo_delivered(order)
            messages.success(request, f"Order {order.po_number or order.pk} is open again.")
        else:
            deliveries.mark_delivered(order, request.user)
            messages.success(request, f"Order {order.po_number or order.pk} from {order.supplier.name} marked delivered.")
            _log(request, order.job, f"Purchase order {order.po_number or order.pk} marked delivered.")
    except deliveries.DeliveryError as exc:
        messages.error(request, str(exc))
    return _back(request, reverse("deliveries"))


@require_POST
def order_reschedule(request, pk):
    if not deliveries.may_change(request.user):
        raise PermissionDenied
    order = get_object_or_404(MaterialOrder.objects.select_related("job", "supplier"), pk=pk)
    raw = (request.POST.get("delivery_date") or "").strip()
    try:
        day = datetime.date.fromisoformat(raw) if raw else None
    except ValueError:
        messages.error(request, "That date was not understood. Use the date picker or year-month-day.")
        return _back(request, reverse("deliveries"))
    try:
        deliveries.reschedule(order, day, request.POST.get("delivery_window", ""), request.POST.get("confirmation_no"))
        if order.status == "placed" and (day or request.POST.get("confirmation_no")) and request.POST.get("confirm"):
            from . import material_lists
            material_lists.set_status(order, "confirmed", request.user)
        messages.success(request, f"Delivery for order {order.po_number or order.pk} is now {day:%b} {day.day}." if day else "Delivery date cleared.")
        _log(request, order.job, f"Purchase order {order.po_number or order.pk}: delivery " + (f"set to {day:%b} {day.day}." if day else "date cleared."))
    except deliveries.DeliveryError as exc:
        messages.error(request, str(exc))
    return _back(request, reverse("deliveries"))
