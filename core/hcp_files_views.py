"""Setup > Import files from Housecall Pro: copy job photos and documents across (rules in core/hcp_files.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import hcp_files as hf
from .models import HcpFileImport
from .roles import may_hcp_import


@never_cache
def hcp_files(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied
    if request.method == "POST":
        act = request.POST.get("action")
        if act == "begin":
            try:
                years = max(1, min(5, int(request.POST.get("years") or 2)))
            except ValueError:
                years = 2
            try:
                trial = max(0, min(1000, int(request.POST.get("max_jobs") or 0)))
            except ValueError:
                trial = 0
            try:
                video_mb = int(request.POST.get("video_mb") or 100)
            except ValueError:
                video_mb = 100
            imp = hf.create(request.user, years, bool(request.POST.get("dry")), trial, bool(request.POST.get("videos")), video_mb if video_mb in (100, 250, 500) else 100)
            err = hf.start(imp.pk)
            if err:
                messages.error(request, err)
        elif act in ("continue", "stop"):
            imp = HcpFileImport.objects.filter(pk=request.POST.get("id") or 0).first()
            if imp is None:
                messages.error(request, "That run no longer exists.")
            elif act == "stop":
                hf.stop(imp.pk)
            else:
                err = hf.start(imp.pk)
                if err:
                    messages.error(request, err)
        return HttpResponseRedirect(reverse("hcp_files"))
    runs = list(HcpFileImport.objects.all()[:8])
    years = 2
    try:
        years = max(1, min(5, int(request.GET.get("years") or 2)))
    except ValueError:
        pass
    ids, n_open, n_done = hf.eligible_jobs(years)
    for r in runs:
        r.mb = round(r.result.get("saved_bytes", 0) / 1_048_576, 1)
        r.pct = round(100 * r.done_pages / r.total_pages) if r.total_pages else 0
        r.no_match = bool(r.result.get("hcp_jobs_read")) and not r.result.get("jobs_matched")
        r.video_mb_would = round(r.result.get("videos_bytes", 0) / 1_048_576)
        r.video_mb_over = round(r.result.get("videos_over_bytes", 0) / 1_048_576)
    return render(request, "core/hcp_files.html", {**admin.site.each_context(request), "title": "Import files from Housecall Pro", "runs": runs, "years": years, "n_open": n_open, "n_done": n_done,
                                                   "key_set": bool(hf.api_key()), "storage_ok": hf.storage_ready(), "running": any(hf.is_running(r) for r in runs)})
