"""The Mentions page (notes that @mention you) and the name list behind the @ box (rules in core/mentions.py)."""
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import mentions, myday
from .models import Employee


def _emp(request):
    emp = myday.employee_for(request.user)
    if emp is None:
        raise PermissionDenied
    return emp


def _can_open(user, job):
    from . import photos
    return bool(user.has_perm("core.view_job") or user.has_perm("core.change_job") or photos.works_on(user, job))


@never_cache
def mentions_page(request):
    emp = _emp(request)
    show = request.GET.get("show", "new")
    rows = [{"m": m, "job": m.note.job, "can_open": _can_open(request.user, m.note.job), "who": (m.note.author.get_full_name() or m.note.author.get_username()) if m.note.author_id else "Someone",
             "html": mentions.render_html(m.note.body)}
            for m in mentions.for_employee(emp, unseen_only=(show != "all"))]
    ctx = {**admin.site.each_context(request), "title": "Mentions", "rows": rows, "show": "all" if show == "all" else "new", "unseen": mentions.unseen_count(emp)}
    return render(request, "core/mentions.html", ctx)


@require_POST
def mentions_seen(request):
    emp = _emp(request)
    ids = [int(x) for x in request.POST.getlist("id") if x.isdigit()]
    mentions.mark_seen(emp, ids or None)
    nxt = request.POST.get("next", "")
    return HttpResponseRedirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else reverse("mentions"))


@never_cache
def mention_names(request):
    """[{n: 'Sarah Pauli', t: 'SarahPauli'}] for the @ box. Names only; any signed-in staff member can see who works here."""
    return JsonResponse({"people": [{"n": e.name, "t": "".join(ch for ch in e.name if ch.isalpha())} for e in Employee.objects.filter(active=True).order_by("name")]})
