"""The printable estimate page and the email button (see core/estimates.py for the rules)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import estimates
from .models import Estimate


def _estimate(pk):
    return get_object_or_404(Estimate.objects.select_related("job__primary_contact", "job__site"), pk=pk)


def _may_view(user):
    return user.has_perm("core.view_estimate") or user.has_perm("core.change_estimate")


def _back(pk, only):
    return reverse("estimate_print", args=[pk]) + ("?only=1" if only else "")


def estimate_print(request, pk):
    est = _estimate(pk)
    if not _may_view(request.user):
        raise PermissionDenied
    only = request.GET.get("only") == "1"
    doc = estimates.build(est, request, only)
    can_email = request.user.has_perm("core.change_estimate")
    context = {
        **admin.site.each_context(request),
        "doc": doc,
        "only": only,
        "title": f"Estimate {doc['number']}",
        "job_url": reverse("admin:core_job_change", args=[est.job_id]) if request.user.has_perm("core.view_job") or request.user.has_perm("core.change_job") else "",
        "edit_url": reverse("admin:core_estimate_change", args=[est.pk]) if request.user.has_perm("core.change_estimate") else "",
        "can_email": can_email,
        "email_ready": estimates.email_ready(),
        "to": doc["customer_email"],
        "subject": estimates.default_subject(doc),
        "message": estimates.default_message(doc),
        "flash": list(messages.get_messages(request)),
    }
    return render(request, "core/estimate_print.html", context)


@require_POST
def estimate_email(request, pk):
    est = _estimate(pk)
    if not request.user.has_perm("core.change_estimate"):
        raise PermissionDenied
    only = request.POST.get("only") == "1"
    to = request.POST.get("to", "")
    try:
        sent = estimates.send_email(est, to, request.POST.get("subject", ""), request.POST.get("message", ""),
                                    user=request.user, request=request, only=only)
    except estimates.EmailError as exc:
        messages.error(request, str(exc))
    else:
        for e in sent:
            admin.site._registry[Estimate].log_change(request, e, f"Emailed to {to.strip()}.")
        messages.success(request, f"Emailed to {to.strip()}. It's saved on the job's communications.")
    return HttpResponseRedirect(_back(pk, only))
