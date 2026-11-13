"""Which pages your team really opens (Setup > Page usage). A small tally, one row per person per page per day, so the menu can be trimmed on evidence.

What is counted: a signed-in person opening one of the app's own pages (a normal page load that worked). What is not: the files a page loads, the
background calls it makes, pages that returned an error, and anything outside /app/. Only the page's internal name and a count are stored.
Counting never gets in the way: if it cannot write, the page still opens. Rows older than a year are removed.
Off with CRM_USAGE=0 (settings.USAGE_TRACKING); the tests switch it on only where they test it.
"""
import logging
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Max, Min, Sum
from django.urls import Resolver404, resolve
from django.utils import timezone

from .models import Employee, PageUse

log = logging.getLogger(__name__)

RETAIN_DAYS = 400
SKIP_PAGES = {"login", "logout", "password_change", "password_change_done", "jsi18n", "two_step_login"}


def enabled():
    return bool(getattr(settings, "USAGE_TRACKING", False))


def trackable(request, response):
    """Is this a real person opening a real page that worked?"""
    if request.method != "GET" or response.status_code != 200:
        return False
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or not request.path.startswith("/app/"):
        return False
    if request.headers.get("x-requested-with") or "text/html" not in (response.get("Content-Type") or ""):
        return False
    match = getattr(request, "resolver_match", None)
    return bool(match and match.url_name and match.url_name not in SKIP_PAGES)


def record(request):
    """Count one page opening. Never raises."""
    try:
        day, page, user_id = timezone.localdate(), request.resolver_match.url_name[:120], request.user.pk
        for _ in range(2):                                           # a second try covers two people creating the same row at once
            if PageUse.objects.filter(day=day, page=page, user_id=user_id).update(views=F("views") + 1):
                return
            try:
                with transaction.atomic():
                    PageUse.objects.create(day=day, page=page, user_id=user_id, views=1)
                return
            except IntegrityError:
                continue
    except Exception:                                                # noqa: BLE001  counting must never break a page
        log.warning("Could not count a page view", exc_info=True)


class UsageMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if enabled() and trackable(request, response):
            record(request)
        return response


def prune(days=RETAIN_DAYS):
    return PageUse.objects.filter(day__lt=timezone.localdate() - timedelta(days=days)).delete()[0]


# --- the report ----------------------------------------------------------------------------------------------------------------------------
def pretty(name):
    """core_job_changelist -> 'Job: list'. Used only for pages that are not in the menu."""
    text = name[5:] if name.startswith("core_") else name
    for suffix, word in (("_changelist", "list"), ("_change", "open one"), ("_add", "add"), ("_delete", "delete"), ("_history", "history")):
        if text.endswith(suffix):
            return f"{text[:-len(suffix)].replace('_', ' ').capitalize()}: {word}"
    return text.replace("_", " ").capitalize()


def catalog():
    """{page name: (title, area)} for every page in the full menu, plus the tab labels. 'Area' is the menu group it sits in."""
    from . import tabs
    out = {}
    for group in settings.NAVIGATION_FULL:
        for item in group.get("items", []):
            try:
                name = resolve(urlparse(str(item["link"])).path).url_name
            except Resolver404:
                continue
            out.setdefault(name, (item["title"], group.get("title", "")))
    for family, entries in tabs.FAMILIES.items():
        for entry in entries:
            out.setdefault(entry[1].split(":")[-1], (entry[0], family.replace("_", " ").capitalize()))
    return out


def report(days=30, today=None):
    today = today or timezone.localdate()
    since = today - timedelta(days=days - 1)
    base = PageUse.objects.filter(day__gte=since)
    cat = catalog()
    roles = dict(Employee.Role.choices)
    by_role = {}
    for row in base.values("page", "user__employee__role").annotate(n=Sum("views")):
        label = roles.get(row["user__employee__role"], "No employee record")
        by_role.setdefault(row["page"], []).append((label, row["n"]))
    rows = []
    for r in base.values("page").annotate(views=Sum("views"), people=Count("user", distinct=True), last=Max("day")).order_by("-views", "page"):
        title, area = cat.get(r["page"], (pretty(r["page"]), ""))
        used_by = ", ".join(f"{label} {n}" for label, n in sorted(by_role.get(r["page"], []), key=lambda x: -x[1]))
        rows.append({"page": r["page"], "title": title, "area": area, "views": r["views"], "people": r["people"], "last": r["last"], "used_by": used_by})
    seen = {r["page"] for r in rows}
    never = sorted(({"title": t, "area": a} for name, (t, a) in cat.items() if name not in seen), key=lambda x: (x["area"], x["title"]))
    first = PageUse.objects.aggregate(first=Min("day"))["first"]
    return {
        "rows": rows, "never": never, "days": days, "since": since,
        "views": sum(r["views"] for r in rows), "pages": len(rows),
        "people": base.values("user").distinct().count(),
        "counting_since": first,
        "partial": bool(first and first > since),             # counting began inside the window, so "not opened" only covers part of it
        "empty": first is None,
    }

