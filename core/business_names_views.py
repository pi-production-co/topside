"""Setup > Import from Housecall Pro > Fix business names (rules in core/business_names.py)."""
import io
import logging

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import business_names as bn
from . import hcp_import as hcp
from .models import HcpImport
from .roles import may_hcp_import

log = logging.getLogger(__name__)
MAX_UPLOAD = 120 * 1024 * 1024


def _guard(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied


@never_cache
def names(request):
    _guard(request)
    if request.method == "POST":
        up = request.FILES.get("customers")
        if not up:
            messages.error(request, "Choose the customer export from Housecall Pro.")
        elif up.size > MAX_UPLOAD:
            messages.error(request, "That file is too big (over 120 MB).")
        else:
            try:
                up.seek(0)
                imp = bn.build(request.user, io.TextIOWrapper(up.file, encoding="utf-8-sig", newline=""))
            except hcp.ImportFileError as exc:
                messages.error(request, str(exc))
            except Exception as exc:  # noqa: BLE001 - say what went wrong instead of a bare server error
                log.exception("Business names: reading the file failed")
                messages.error(request, f"Something went wrong while reading the file ({type(exc).__name__}: {str(exc)[:160]}). Nothing was changed.")
            else:
                return HttpResponseRedirect(reverse("hcp_names_review", args=[imp.pk]))
        return HttpResponseRedirect(reverse("hcp_names"))
    return render(request, "core/hcp_names.html", {**admin.site.each_context(request), "title": "Fix business names", "imp": None})


@never_cache
def names_review(request, pk):
    _guard(request)
    imp = HcpImport.objects.filter(pk=pk, summary__kind="names").exclude(status=HcpImport.Status.DISCARDED).first()
    if imp is None:
        raise Http404
    if request.method == "POST":
        act = request.POST.get("action")
        if act == "discard" and imp.status == HcpImport.Status.PREVIEW:
            HcpImport.objects.filter(pk=imp.pk).update(status=HcpImport.Status.DISCARDED, payload={})
            messages.success(request, "Thrown away. Nothing was changed.")
            return HttpResponseRedirect(reverse("hcp_names"))
        if act == "apply":
            try:
                n = bn.apply(request.user, imp, request.POST.get("expect"))
                messages.success(request, f"{n} customer name{'s' if n != 1 else ''} fixed. The person's name was kept as the contact person.")
            except ValueError as exc:
                messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("hcp_names_review", args=[imp.pk]))
    rows = imp.payload.get("rows", [])
    return render(request, "core/hcp_names.html", {**admin.site.each_context(request), "title": "Fix business names", "imp": imp, "s": imp.summary, "rows": rows[:bn.SHOW], "total": len(rows)})
