"""Setup > Import from Housecall Pro: upload the two exports, review what would happen, then import (see core/hcp_import.py)."""
import io
import logging

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import backup
from . import hcp_import as hcp
from .models import HcpImport
from .roles import may_hcp_import

log = logging.getLogger(__name__)
MAX_UPLOAD = 120 * 1024 * 1024


def _guard(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied


def _text(upload):
    upload.seek(0)
    return io.TextIOWrapper(upload.file, encoding="utf-8-sig", newline="")


def hcp_import(request):
    _guard(request)
    if request.method == "POST":
        cust, jobs = request.FILES.get("customers"), request.FILES.get("jobs")
        if not cust or not jobs:
            messages.error(request, "Choose both files: the customer export and the job export.")
        elif cust.size > MAX_UPLOAD or jobs.size > MAX_UPLOAD:
            messages.error(request, "One of those files is too big (over 120 MB). Export a smaller date range.")
        else:
            try:
                imp = hcp.build_import(request.user, _text(cust), _text(jobs))
            except hcp.ImportFileError as exc:
                messages.error(request, str(exc))
            except Exception as exc:  # noqa: BLE001 - say what went wrong instead of a bare server error; the full trace is in the server log
                log.exception("HCP import: reading the files failed")
                hcp.fresh_connection()
                messages.error(request, f"Something went wrong while reading the files ({type(exc).__name__}: {str(exc)[:160]}). Nothing was imported.")
            else:
                return HttpResponseRedirect(reverse("hcp_review", args=[imp.pk]))
        return HttpResponseRedirect(reverse("hcp_import"))
    recent = HcpImport.objects.exclude(status=HcpImport.Status.DISCARDED)[:5]
    state, last = backup.status()
    context = {**admin.site.each_context(request), "title": "Import from Housecall Pro", "recent": recent,
               "backup_state": state, "backups_url": reverse("backups")}
    return render(request, "core/hcp_import.html", context)


def _get(pk):
    imp = HcpImport.objects.defer("payload").filter(pk=pk).first()
    if imp is None or imp.status == HcpImport.Status.DISCARDED:
        raise Http404
    return imp


@never_cache
def hcp_review(request, pk):
    _guard(request)
    imp = _get(pk)
    context = {**admin.site.each_context(request), "title": "Import from Housecall Pro", "imp": imp, "s": imp.summary, "r": imp.result,
               "act_url": reverse("hcp_act", args=[pk]), "status_url": reverse("hcp_status", args=[pk]),
               "running": hcp.is_running(imp)}
    return render(request, "core/hcp_review.html", context)


def hcp_act(request, pk):
    _guard(request)
    if request.method != "POST":
        raise Http404
    _get(pk)
    action = request.POST.get("action")
    if action == "start":
        error = hcp.start(pk)
        if error:
            messages.error(request, error)
    elif action == "discard":
        hcp.discard(pk)
        messages.success(request, "Thrown away. Nothing was imported and the uploaded data was deleted.")
        return HttpResponseRedirect(reverse("hcp_import"))
    return HttpResponseRedirect(reverse("hcp_review", args=[pk]))


@never_cache
def hcp_status(request, pk):
    _guard(request)
    imp = _get(pk)
    return JsonResponse({"status": imp.status, "done": imp.done_steps, "total": imp.total_steps, "message": imp.message,
                         "stalled": imp.status == HcpImport.Status.RUNNING and not hcp.is_running(imp)})
