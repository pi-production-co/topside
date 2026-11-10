"""Materials > Import price book: upload a spreadsheet saved as CSV, look at what would happen, then import (core/pricebook_import.py)."""
import io

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import pricebook_import as pb

MAX_UPLOAD = 5 * 1024 * 1024
KEY = "pricebook_plan"


def may_import(user):
    from .roles import is_executive
    return user.has_perm("core.add_pricebookitem") and user.has_perm("core.change_pricebookitem") and not is_executive(user)


def _text(upload):
    raw = upload.read()
    try:
        return io.StringIO(raw.decode("utf-8-sig"), newline="")
    except UnicodeDecodeError:
        return io.StringIO(raw.decode("cp1252"), newline="")


@never_cache
def pricebook_import(request):
    if not may_import(request.user):
        raise PermissionDenied
    here = reverse("pricebook_import")
    if request.GET.get("sample"):
        resp = HttpResponse(pb.SAMPLE, content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="price-book-sample.csv"'
        return resp
    ctx = {**admin.site.each_context(request), "title": "Import price book", "sample_url": here + "?sample=1", "list_url": reverse("admin:core_pricebookitem_changelist")}
    if request.method == "POST" and request.POST.get("do") == "import":
        saved = request.session.get(KEY)
        if not saved:
            messages.error(request, "That preview has expired. Upload the file again.")
            return HttpResponseRedirect(here)
        made = pb.apply(saved)
        request.session.pop(KEY, None)
        messages.success(request, f"{made['new']} items added and {made['update']} updated in the price book.")
        return HttpResponseRedirect(ctx["list_url"])
    if request.method == "POST":
        upload = request.FILES.get("sheet")
        if not upload:
            messages.error(request, "Choose the CSV file first.")
        elif upload.size > MAX_UPLOAD:
            messages.error(request, "That file is over 5 MB.")
        else:
            try:
                plan = pb.make_plan(pb.parse(_text(upload)))
            except pb.FileError as exc:
                messages.error(request, str(exc))
            else:
                request.session[KEY] = plan
                ctx.update(preview=True, plan=plan, n=pb.counts(plan), shown=[r for r in plan if r["action"] != "same"][:300],
                           warnings=[r for r in plan if r["warn"]][:40])
    return render(request, "core/pricebook_import.html", ctx)
