"""Pages for the staff estimate workflow: copy as a new version, mark accepted, price-book fill."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from . import estimate_workflow as wf, estimates
from .models import Estimate, PriceBookItem


def _estimate(pk):
    return get_object_or_404(Estimate.objects.select_related("job__primary_contact", "job__site"), pk=pk)


def _ctx(request, est, title):
    return {**admin.site.each_context(request), "title": title, "est": est, "number": estimates.number(est),
            "total": estimates.money(est.total_cents), "back": reverse("admin:core_estimate_change", args=[est.pk])}


@require_http_methods(["GET", "POST"])
def estimate_copy(request, pk):
    est = _estimate(pk)
    if not (request.user.has_perm("core.change_estimate") and request.user.has_perm("core.add_estimate")):
        raise PermissionDenied
    group = wf.version_group(est)
    nxt = max(e.version for e in Estimate.objects.filter(job=est.job)) + 1
    if request.method == "POST":
        try:
            new = wf.copy_version(est)
        except wf.WorkflowError as exc:
            messages.error(request, str(exc))
            return HttpResponseRedirect(reverse("admin:core_estimate_change", args=[est.pk]))
        messages.success(request, f"Copied to version {new.version} as a draft. Change what is different, then send it.")
        return HttpResponseRedirect(reverse("admin:core_estimate_change", args=[new.pk]))
    return render(request, "core/estimate_action.html", {**_ctx(request, est, "Copy as a new version"), "mode": "copy", "next_version": nxt, "options": len(group)})


@require_http_methods(["GET", "POST"])
def estimate_accept(request, pk):
    est = _estimate(pk)
    if not request.user.has_perm("core.change_estimate"):
        raise PermissionDenied
    error = ""
    if request.method == "POST":
        try:
            pct = int((request.POST.get("deposit") or "0").strip() or 0)
        except ValueError:
            pct = -1
        if not request.user.has_perm("core.add_invoice"):
            pct = 0
        try:
            res = wf.accept_by_staff(est, request.user, request.POST.get("how", ""), request.POST.get("signer", ""), pct)
        except wf.WorkflowError as exc:
            error = str(exc)
        else:
            bits = ["Marked accepted. The job's price and sold date are set."]
            if res["moved"]:
                bits.append("The job moved to Contracted.")
            if res["deposit"]:
                bits.append("A draft deposit invoice was created.")
            messages.success(request, " ".join(bits))
            return HttpResponseRedirect(reverse("job_overview", args=[est.job_id]) if request.user.has_perm("core.view_job") or request.user.has_perm("core.change_job") else reverse("admin:core_estimate_change", args=[est.pk]))
    return render(request, "core/estimate_action.html", {**_ctx(request, est, "Mark as accepted"), "mode": "accept", "error": error,
                                                         "hows": wf.HOW.items(), "deposit_default": wf.default_deposit_percent(est), "can_deposit": request.user.has_perm("core.add_invoice"),
                                                         "post": request.POST})


@require_GET
def pricebook_item(request, pk):
    """Used by the estimate line rows: picking a price-book item fills in the description, price and cost."""
    if not (request.user.has_perm("core.change_estimate") or request.user.has_perm("core.add_estimate")):
        raise PermissionDenied
    item = get_object_or_404(PriceBookItem, pk=pk)
    return JsonResponse({"description": item.name, "price_cents": item.price_cents, "cost_cents": item.cost_cents})


def follow_up_auto_plan():
    from . import follow_up_auto
    return follow_up_auto.plan()


@require_http_methods(["GET", "POST"])
def follow_ups(request):
    """Sent estimates with no answer yet, and a Remind button for each."""
    from . import close_forecast, followups

    u = request.user
    if not (u.has_perm("core.view_estimate") or u.has_perm("core.change_estimate")):
        raise PermissionDenied
    can_send = u.has_perm("core.change_estimate")
    try:
        days = int(request.GET.get("days") or request.POST.get("days") or followups.DEFAULT_DAYS)
    except ValueError:
        days = followups.DEFAULT_DAYS
    days = days if days in followups.CHOICES else followups.DEFAULT_DAYS
    can_plan = u.has_perm("core.change_brandsettings")
    if request.method == "POST" and request.POST.get("do") == "plan":
        from . import follow_up_auto
        if not can_plan:
            raise PermissionDenied
        try:
            p = follow_up_auto.save_plan(request.POST.get("enabled") == "1", request.POST.get("first_days"), request.POST.get("second_days"), request.POST.get("third_days"))
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, ("Automatic follow-ups are on for estimates sent from today. " if p.enabled else "Automatic follow-ups are off. ") + "Saved.")
        return HttpResponseRedirect(reverse("follow_ups") + f"?days={days}")
    if request.method == "POST":
        if not can_send:
            raise PermissionDenied
        est = get_object_or_404(Estimate, pk=request.POST.get("estimate") or 0)
        try:
            row = followups.send_reminder(est, u, request, request.POST.get("message", ""))
        except followups.FollowUpError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Reminder emailed to {row['customer']} ({row['email']}). It's saved on the job's communications.")
        return HttpResponseRedirect(reverse("follow_ups") + f"?days={days}")
    rows = followups.due(days)
    ctx = {**admin.site.each_context(request), "title": "Estimate follow-ups", "rows": rows, "days": days, "choices": followups.CHOICES,
           "can_send": can_send, "mail_ready": estimates.email_ready(), "can_plan": can_plan, "plan": follow_up_auto_plan(),
           "can_flag": u.has_perm("core.change_job"), "guess_levels": close_forecast.LEVELS, "request_path": request.get_full_path(),
           "total": estimates.money(sum(r["total_cents"] for r in rows))}
    return render(request, "core/follow_ups.html", ctx)
