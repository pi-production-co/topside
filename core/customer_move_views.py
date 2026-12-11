"""Business-name review page and the 'back to prospect' buttons (rules in core/customer_moves.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import accounting_switch, customer_moves as cm
from .models import Contact


def _guard(request):
    if not request.user.has_perm("core.change_contact"):
        raise PermissionDenied


def names_page(request):
    _guard(request)
    rows = cm.review_candidates()
    return render(request, "core/business_names.html", {**admin.site.each_context(request), "title": "Business names to review", "rows": rows, "total": cm.review_count(), "qb_on": accounting_switch.quickbooks_on()})


@require_POST
def names_save(request, pk):
    _guard(request)
    c = get_object_or_404(Contact, pk=pk)
    log = admin.site._registry[Contact].log_change
    try:
        if request.POST.get("action") == "fine":
            cm.mark_fine(c)
            log(request, c, "Name checked on the business-names review page: fine as it is.")
        else:
            cm.save_names(c, request.POST.get("name"), request.POST.get("contact_person"))
            log(request, c, "Name and contact person updated on the business-names review page.")
            messages.success(request, f"Saved {c.name}.")
    except cm.MoveError as exc:
        messages.error(request, str(exc))
    return HttpResponseRedirect(reverse("business_names") + f"#c{c.pk}")


@require_POST
def back_to_prospect(request, pk):
    if not (request.user.has_perm("core.change_contact") and request.user.has_perm("core.change_prospect") and request.user.has_perm("core.add_prospect")):
        raise PermissionDenied
    c = get_object_or_404(Contact, pk=pk)
    try:
        p = cm.back_to_prospect(c, request.user)
    except cm.MoveError as exc:
        messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("customer_page", args=[c.pk]))
    admin.site._registry[Contact].log_change(request, c, "Moved back to the prospect list.")
    messages.success(request, f"{c.name} is back on the prospect list. Follow up on {p.follow_up_on:%b} {p.follow_up_on.day}.")
    return HttpResponseRedirect(reverse("admin:core_prospect_change", args=[p.pk]))


@require_POST
def make_customer_again(request, pk):
    _guard(request)
    c = get_object_or_404(Contact, pk=pk)
    cm.make_customer_again(c)
    admin.site._registry[Contact].log_change(request, c, "Moved back to customers from the prospect list.")
    messages.success(request, f"{c.name} is a customer again.")
    return HttpResponseRedirect(reverse("customer_page", args=[c.pk]))
