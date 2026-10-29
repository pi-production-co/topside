"""Setup > Snippets (the library), and sending an email snippet from a lead's page (rules in core/snippets.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import snippets, texting
from .models import Prospect, Snippet


def can_manage(request):
    return request.user.has_perm("core.change_snippet")


@never_cache
def snippets_page(request):
    if not can_manage(request):
        raise PermissionDenied
    if request.method == "POST":
        action, pk = request.POST.get("action"), request.POST.get("id", "")
        sn = Snippet.objects.filter(pk=pk).first() if pk.isdigit() else None
        if action == "delete" and sn:
            sn.delete()
            messages.success(request, "Deleted.")
        elif action == "save":
            name, body = (request.POST.get("name") or "").strip()[:100], (request.POST.get("body") or "").strip()
            kind = request.POST.get("kind") if request.POST.get("kind") in dict(Snippet.Kind.choices) else Snippet.Kind.SCRIPT
            if not name or not body:
                messages.error(request, "A snippet needs a name and some text.")
            else:
                sn = sn or Snippet(position=(Snippet.objects.order_by("-position").values_list("position", flat=True).first() or 0) + 1)
                sn.name, sn.kind, sn.body = name, kind, body
                sn.subject = (request.POST.get("subject") or "").strip()[:200] if kind == Snippet.Kind.EMAIL else ""
                sn.active = bool(request.POST.get("active"))
                sn.save()
                messages.success(request, "Saved.")
        return HttpResponseRedirect(reverse("snippets"))
    ctx = {**admin.site.each_context(request), "title": "Snippets", "items": Snippet.objects.all(), "kinds": Snippet.Kind.choices, "new": request.GET.get("add")}
    return render(request, "core/snippets.html", ctx)


def snippet_send(request, pk, snippet_id):
    if request.method != "POST":
        raise Http404
    if not request.user.has_perm("core.change_prospect"):
        raise PermissionDenied
    p = Prospect.objects.filter(pk=pk).first()
    sn = Snippet.objects.filter(pk=snippet_id, active=True).first()
    if not p or not sn:
        raise Http404
    try:
        subject = snippets.send_email(sn, p, request.user)
        messages.success(request, f"Emailed {p.name}: {subject}")
    except snippets.SnippetError as exc:
        messages.error(request, str(exc))
    return HttpResponseRedirect(reverse("prospect_timeline", args=[pk]))


def snippet_send_text(request, pk, snippet_id):
    """Send a text snippet to a lead through Topside (r246). The same consent and STOP rules as the Texts page apply."""
    if request.method != "POST":
        raise Http404
    if not request.user.has_perm("core.change_prospect"):
        raise PermissionDenied
    p = Prospect.objects.filter(pk=pk).first()
    sn = Snippet.objects.filter(pk=snippet_id, active=True, kind=Snippet.Kind.TEXT).first()
    if not p or not sn:
        raise Http404
    _, body = snippets.render(sn, p, user=request.user)
    try:
        texting.send(request.user, p.phone, body)
        messages.success(request, f"Texted {p.name}.")
    except texting.TextError as exc:
        messages.error(request, str(exc))
    return HttpResponseRedirect(reverse("prospect_timeline", args=[pk]))
