"""Write, publish and remove a job's daily work reports (r268). Rules in core/daily_reports.py."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import daily_reports as dr
from .models import DailyReport, Job


def _back(job):
    return HttpResponseRedirect(reverse("job_overview", args=[job.pk]) + "#jo-daily")


@require_http_methods(["GET", "POST"])
def daily_report_edit(request, pk):
    job = get_object_or_404(Job.objects.select_related("site", "primary_contact"), pk=pk)
    if not dr.can_manage(request.user):
        raise PermissionDenied
    src = request.POST if request.method == "POST" else request.GET
    day = dr.parse_day(src.get("day"))
    existing = DailyReport.objects.filter(job=job, day=day).first()
    error = ""
    if request.method == "POST":
        act = request.POST.get("action", "draft")
        if act == "delete":
            if existing:
                existing.delete()
                messages.success(request, "That day's report was deleted.")
            return _back(job)
        if act == "unpublish":
            if existing:
                dr.unpublish(existing)
                messages.success(request, "The customer can no longer see that report.")
            return _back(job)
        try:
            r = dr.save(job, request.user, day, request.POST.get("summary", ""), request.POST.getlist("photo"), publish=(act == "publish"))
        except dr.ReportError as e:
            error = str(e)
        else:
            admin.site._registry[Job].log_change(request, job, f"Daily report for {day:%b} {day.day}: {'published' if r.published_at else 'saved as a draft'}.")
            if act == "publish":
                messages.success(request, "Published. The customer can see it on their project page.")
                if request.POST.get("notify"):
                    try:
                        way = dr.notify(r, request)
                        messages.success(request, f"The customer was told by {way}.")
                    except dr.ReportError as e:
                        messages.warning(request, f"Published, but the customer was not notified: {e}")
            else:
                messages.success(request, "Saved." if r.published_at else "Saved as a draft. The customer cannot see it yet.")
            return _back(job)
    photos = dr.day_photos(job, day)
    chosen = {p.pk for p in existing.photos.all()} if existing else {p.pk for p in photos}
    if request.method == "POST":
        chosen = {int(i) for i in request.POST.getlist("photo") if i.isdigit()}
    summary = request.POST.get("summary") if request.method == "POST" else (existing.summary if existing else dr.prefill(job, day))
    ctx = {**admin.site.each_context(request), "title": "Daily report", "job": job, "day": day, "existing": existing, "photos": photos, "chosen": chosen,
           "summary": summary, "error": error, "today": timezone.localdate(), "has_portal": bool(job.portal_token),
           "job_url": reverse("job_overview", args=[job.pk])}
    return render(request, "core/daily_report_form.html", ctx)
