"""Lead page helpers (r247): summarize a lead, draft a reply, and text a lead from their page. Rules in core/ai_assist.py and core/texting.py."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import ai_assist, texting
from .models import Prospect


def _prospect(request, pk):
    if not request.user.has_perm("core.change_prospect"):
        raise PermissionDenied
    return get_object_or_404(Prospect, pk=pk)


def _back(pk):
    return HttpResponseRedirect(reverse("prospect_timeline", args=[pk]) + "#lt-ai")


@require_POST
def summarize(request, pk):
    p = _prospect(request, pk)
    try:
        ai_assist.summarize(p)
    except ai_assist.AiError as exc:
        messages.error(request, str(exc))
    return _back(pk)


@require_POST
def draft(request, pk):
    p = _prospect(request, pk)
    try:
        d = ai_assist.draft(p, request.POST.get("kind", ""), request.POST.get("instruction", ""))
    except ai_assist.AiError as exc:
        messages.error(request, str(exc))
        return _back(pk)
    request.session[f"ai_draft_{pk}"] = d
    messages.success(request, "Here is a first draft. Read it, change what you like, and send it yourself.")
    return HttpResponseRedirect(reverse("prospect_timeline", args=[pk]) + ("#lt-reply" if d["kind"] == "email" else "#lt-text"))


@require_POST
def send_text(request, pk):
    p = _prospect(request, pk)
    if not p.phone:
        raise Http404
    try:
        texting.send(request.user, p.phone, request.POST.get("body", ""))
        messages.success(request, f"Texted {p.name}.")
    except texting.TextError as exc:
        messages.error(request, str(exc))
    return HttpResponseRedirect(reverse("prospect_timeline", args=[pk]) + "#lt-text")
