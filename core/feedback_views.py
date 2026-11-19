"""Send feedback (r345): any signed-in person can tell the office what confused them, what is not working, or an idea. Owners read it on Setup > Feedback (the model's admin).

What is kept: the words, the kind, who sent it, and the page they were on (its address without anything after a "?", and its title). Nothing else about the person's screen or
activity is recorded. At most 10 a person an hour, so a stuck button cannot flood the list.
"""
from datetime import timedelta
from urllib.parse import urlsplit

from django.contrib import admin, messages
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from .models import Feedback

MAX_WORDS = 2000
PER_HOUR = 10


def safe_path(raw):
    """A page address of this site to remember (no host, no query), or ''."""
    raw = (raw or "").strip()[:400]
    if not raw.startswith("/") or raw.startswith("//") or "\\" in raw:
        return ""
    return urlsplit(raw).path[:300]


@never_cache
def feedback_form(request):
    u = request.user
    page = safe_path(request.POST.get("from") or request.GET.get("from"))
    title = (request.POST.get("title") or request.GET.get("title") or "").strip()[:200]
    if request.method == "POST":
        text = (request.POST.get("message") or "").strip()
        kind = request.POST.get("kind") if request.POST.get("kind") in Feedback.Kind.values else Feedback.Kind.CONFUSING
        recent = Feedback.objects.filter(user=u, created_at__gte=timezone.now() - timedelta(hours=1)).count()
        if len(text) < 3:
            messages.error(request, "Please write a few words about what happened.")
        elif len(text) > MAX_WORDS:
            messages.error(request, f"Please keep it under {MAX_WORDS:,} characters.")
        elif recent >= PER_HOUR:
            messages.error(request, "You have sent a lot just now. Please wait a little, or tell someone at the office.")
        else:
            screen = request.POST.get("screen") if request.POST.get("screen") in ("phone", "computer") else ""
            Feedback.objects.create(user=u, who=(u.get_full_name() or u.get_username())[:150], kind=kind, message=text, page=page, page_title=title, screen=screen)
            messages.success(request, "Thank you. It was saved, and the office will read it.")
            return HttpResponseRedirect(page or reverse("getting_started"))
        return render(request, "core/feedback_form.html", {**admin.site.each_context(request), "title": "Send feedback", "page": page, "page_title": title, "kinds": Feedback.Kind.choices,
                                                           "kind": kind, "text": text, "max": MAX_WORDS})
    return render(request, "core/feedback_form.html", {**admin.site.each_context(request), "title": "Send feedback", "page": page, "page_title": title, "kinds": Feedback.Kind.choices,
                                                       "kind": Feedback.Kind.CONFUSING, "text": "", "max": MAX_WORDS})
