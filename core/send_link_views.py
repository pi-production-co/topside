"""The one button behind every 'send this link to the customer' form (rules in core/send_link.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import send_link
from .models import Job


def _next(request, job):
    nxt = request.POST.get("next", "")
    if nxt.startswith("/") and not nxt.startswith("//"):
        return nxt
    return reverse("job_overview", args=[job.pk])


@require_POST
def send_link_view(request):
    kind, pk = request.POST.get("kind", ""), request.POST.get("pk", "")
    t = send_link.target(kind, int(pk)) if kind in send_link.KINDS and pk.isdigit() else None
    if t is None:
        raise Http404
    if not send_link._check_user(kind, t.obj, request.user):
        raise PermissionDenied
    via, to = request.POST.get("via"), request.POST.get("to", "")
    try:
        if via == "email":
            send_link.send_email(t, to, request.POST.get("subject", ""), request.POST.get("message", ""), request)
            messages.success(request, f"Emailed the {t.label} link to {to.strip()}. It's saved on the job's communications.")
        elif via == "sms":
            send_link.send_text(t, to, request.POST.get("message", ""), request)
            messages.success(request, f"Texted the {t.label} link. It's saved on the job's communications.")
        else:
            raise send_link.SendLinkError("That button was not understood.")
    except send_link.SendLinkError as exc:
        messages.error(request, str(exc))
    else:
        admin.site._registry[Job].log_change(request, t.job, f"Sent the {t.label} link by {'email' if via == 'email' else 'text'}.")
    return HttpResponseRedirect(_next(request, t.job))
