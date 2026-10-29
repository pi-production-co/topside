"""Setup > New lead emails, and the public unsubscribe page (rules in core/lead_sequence.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import branding, estimates, lead_sequence as ls, texting


def texting_ready():
    return texting.auto_ready()

from .models import Prospect


def can_manage(request):
    return request.user.has_perm("core.change_leadsequence")


@never_cache
def sequence_page(request):
    if not can_manage(request):
        raise PermissionDenied
    seq = ls.current()
    if request.method == "POST":
        days, subjects, bodies = request.POST.getlist("days"), request.POST.getlist("subject"), request.POST.getlist("body")
        kinds = request.POST.getlist("kind") or ["email"] * len(days)
        rows = list(zip(days, kinds, subjects, bodies))
        try:
            ls.save(bool(request.POST.get("enabled")), rows)
        except ls.SequenceError as exc:
            messages.error(request, str(exc))
        else:
            if request.POST.get("enabled") and not estimates.email_ready():
                messages.warning(request, "Saved, but nothing will send yet: email is not set up on the server.")
            else:
                messages.success(request, "Saved.")
        return HttpResponseRedirect(reverse("lead_sequence"))
    brand = branding.current(request)
    steps = list(seq.steps.all())
    for st in steps:
        st.preview_subject, st.preview_body = ls.preview(st, brand) if st.body else ("", "")
    blank = request.GET.get("add") and len(steps) < ls.MAX_STEPS
    ctx = {**admin.site.each_context(request), "title": "New lead emails", "seq": seq, "steps": steps, "blank": blank, "next_day": (steps[-1].days_after + 7) if steps else 0, "stats": ls.stats(), "ready": estimates.email_ready(),
           "has_address": bool(brand.company_address), "max_steps": ls.MAX_STEPS, "text_ready": texting_ready(), "text_limit": ls.TEXT_LIMIT}
    return render(request, "core/lead_sequence.html", ctx)


def unsubscribe(request, token):
    """Public. Opening the link only asks; pressing the button is what stops the emails (so mail scanners can't do it by accident)."""
    p = ls.prospect_for(token)
    brand = branding.current(request)
    done = False
    if p and request.method == "POST":
        if not p.email_opt_out:
            p.email_opt_out = True
            p.save(update_fields=["email_opt_out", "updated_at"])
        done = True
    resp = render(request, "core/sequence_unsubscribe.html", {"valid": bool(p), "done": done, "name": brand.company_name, "color": brand.primary_color or branding.STOCK_COLOR})
    resp["Referrer-Policy"] = "no-referrer"
    return resp
