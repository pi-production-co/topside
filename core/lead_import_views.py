"""Sales > Import leads: a CSV file, pasted rows, or a Google Sheet/Doc link into the Prospects list (rules in core/lead_import.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import lead_import as li
from .models import Employee


def _allowed(request):
    from .roles import is_executive
    return request.user.has_perm("core.add_prospect") and not is_executive(request.user)


def _mapping_from_post(post, headers):
    out = {}
    for i in range(len(headers)):
        f = post.get(f"map_{i}", "")
        if f in li.FIELD_KEYS and f not in out.values():
            out[i] = f
    return out


@never_cache
def import_page(request):
    if not _allowed(request):
        raise PermissionDenied
    staff = list(Employee.objects.filter(active=True).order_by("name"))
    ctx = {**admin.site.each_context(request), "title": "Import leads", "stage": "start", "fields": li.FIELDS, "staff": staff}
    if request.method != "POST":
        return render(request, "core/lead_import.html", ctx)
    step = request.POST.get("step", "preview")
    if step == "undo":
        removed, kept = li.undo((request.POST.get("batch") or "")[:12])
        messages.success(request, f"Removed {removed} imported {'person' if removed == 1 else 'people'}." + (f" {kept} had already been worked, so they were kept." if kept else ""))
        return HttpResponseRedirect(reverse("import_leads"))
    try:
        if step == "preview":
            text, label = li.read_source(request.FILES.get("file"), request.POST.get("pasted", ""), request.POST.get("link", ""))
        else:
            text, label = request.POST.get("text", ""), request.POST.get("label", "") or "an import"
        headers, rows = li.parse(text)
    except li.ImportError_ as exc:
        messages.error(request, str(exc))
        return render(request, "core/lead_import.html", ctx)
    mapping = _mapping_from_post(request.POST, headers) if request.POST.get("mapped") else li.guess_mapping(headers)
    assign = Employee.objects.filter(pk=request.POST.get("assign_all") or 0, active=True).first()
    source_all = (request.POST.get("source_all") or "").strip()[:100]
    follow = li.clean_date(request.POST.get("follow_up") or "") if request.POST.get("follow_up") else timezone.localdate()
    if step == "preview" and not request.POST.get("mapped"):
        follow = timezone.localdate()
    has_name = "name" in mapping.values() or "first_name" in mapping.values() or "last_name" in mapping.values()
    has_contact = "phone" in mapping.values() or "email" in mapping.values()
    items = li.plan(rows, mapping, assign, source_all, follow)
    counts = li.summary(items)
    columns = [{"i": i, "header": h, "field": mapping.get(i, ""), "sample": next((r[i] for r in rows if r[i]), "")} for i, h in enumerate(headers)]
    ctx.update(stage="preview", text=text, label=label, columns=columns, counts=counts, total=len(items), has_name=has_name, has_contact=has_contact,
               shown=[i for i in items if i["status"] != "new"][:50], sample=[i for i in items if i["status"] == "new"][:8],
               assign_all=assign.pk if assign else "", source_all=source_all, follow=follow.isoformat() if follow else "", emails_on=bool(request.POST.get("emails_on")))
    if step == "import":
        if not (has_name and has_contact):
            messages.error(request, "Pick which column is the name and which is the phone or email first.")
            return render(request, "core/lead_import.html", ctx)
        res = li.commit(items, label, emails_on=bool(request.POST.get("emails_on")))
        ctx.update(stage="done", res=res)
    return render(request, "core/lead_import.html", ctx)
