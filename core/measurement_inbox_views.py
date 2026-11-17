"""Paperwork > Report inbox: roof measurement report PDFs waiting for a job, and the ones attached lately (rules in core/measurement_inbox.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import lead_inbox, measurement_inbox as mi
from .models import Job, MeasurementInbox
from .roles import sees_measurement

MAX_FILES = 20
MAX_SHOWN = 60


def _can_change(user):
    return user.has_perm("core.add_measurementreport")


def _job_from(request):
    """The job chosen in the form: the dropdown's id, or a typed job number."""
    raw = (request.POST.get("job") or "").strip()
    if raw.isdigit():
        return Job.objects.filter(pk=int(raw)).first()
    typed = (request.POST.get("job_number") or "").strip()
    return Job.objects.filter(job_number__iexact=typed).first() if typed else None


@never_cache
def inbox(request):
    u = request.user
    if not sees_measurement(request):
        raise PermissionDenied
    can = _can_change(u)
    if request.method == "POST":
        if not can:
            raise PermissionDenied
        act = request.POST.get("action")
        try:
            if act == "upload":
                files = request.FILES.getlist("pdfs")[:MAX_FILES]
                if not files:
                    raise ValidationError("Choose one or more report PDFs.")
                kept = skipped = 0
                for f in files:
                    item = mi.take_pdf(f.read(), f.name, "upload")
                    kept, skipped = (kept + 1, skipped) if item else (kept, skipped + 1)
                if kept:
                    messages.success(request, f"{kept} report{'s' if kept != 1 else ''} added.")
                if skipped:
                    messages.warning(request, f"{skipped} file{'s were' if skipped != 1 else ' was'} not added (not a PDF, too big, or already in the inbox).")
            elif act == "attach":
                item = MeasurementInbox.objects.filter(pk=request.POST.get("item") or 0).first()
                job = _job_from(request)
                if item is None:
                    raise ValidationError("That report is gone.")
                if job is None:
                    raise ValidationError("Pick the job, or type its job number.")
                mi.attach(item, job, u)
                messages.success(request, f"Attached to job {job.job_number or job.pk}." + ("" if item.provider else " The numbers on this report could not be read, so only the file was attached."))
            elif act == "ignore":
                item = MeasurementInbox.objects.filter(pk=request.POST.get("item") or 0).first()
                if item:
                    mi.ignore(item)
                    messages.success(request, "Ignored.")
            elif act == "undo":
                item = MeasurementInbox.objects.filter(pk=request.POST.get("item") or 0).first()
                if item:
                    mi.undo(item)
                    messages.success(request, "Taken back off the job. It is waiting for a job again.")
            elif act == "check_mail":
                out = lead_inbox.poll()
                if out.get("error"):
                    messages.error(request, out["error"])
                else:
                    messages.success(request, f"Checked the mailbox: {out['reports']} new report{'s' if out['reports'] != 1 else ''} found." if out.get("reports") else "Checked the mailbox: no new reports.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        return HttpResponseRedirect(reverse("measurement_inbox"))

    try:
        lead_inbox.poll_if_stale()                                  # a quick look at the mailbox when the page is opened (at most every few minutes)
    except Exception:                                               # noqa: BLE001 - the page must open even if the mailbox cannot be read
        pass
    waiting = []
    for item in MeasurementInbox.objects.filter(status=MeasurementInbox.Status.NEW)[:MAX_SHOWN]:
        jobs, open_jobs = mi.candidate_jobs(item.parsed) if item.address else ([], [])
        waiting.append({"item": item, "p": item.parsed or {}, "jobs": jobs[:8], "best": (open_jobs[0] if open_jobs else (jobs[0] if jobs else None))})
    recent = list(MeasurementInbox.objects.filter(status=MeasurementInbox.Status.ATTACHED).select_related("job", "attached_by")[:15])
    return render(request, "core/measurement_inbox.html", {
        **admin.site.each_context(request), "title": "Report inbox", "waiting": waiting, "recent": recent, "can": can,
        "mail_on": lead_inbox.imap_configured() or lead_inbox.graph_configured()})
