"""After saving or deleting a record, go back to the page you came from (r390).

Before, a record form sent you to that record's list ("Schedule entries", "All jobs", "Records") after Save or Delete, whatever page
you had opened it from. Now the form remembers where you were:

  * an explicit ?next=/app/... on the form's address (a link that wants a particular place), else
  * the page that linked to the form (the browser's Referer, which this app sends for its own pages only).

That address rides along in a hidden field (_return_to), so it survives a form with a mistake in it, "Save and continue editing" and
"Save and add another", and the Delete page. Save, and Delete, then go back there. Nothing changes when there is no usable address
(a bookmark, a new tab): the list, as before.

Never followed: another site, the form itself, the sign-in page, or a "pick a job" page in between (after saving there, the record's
job page is used instead, when the person may see it). Records with their own rule keep it: a job and an estimate go to the job's page,
and a visit booked from the Schedule board goes back to the board.
"""
from urllib.parse import urlencode, urlsplit

from django.http import HttpResponseRedirect
from django.urls import Resolver404, resolve, reverse
from django.utils.http import url_has_allowed_host_and_scheme

FIELD = "_return_to"
NEVER = {"login", "logout", "admin:login", "admin:logout", "two_step_verify"}
PICKERS = {"visit_pick_job", "estimate_pick_job", "invoice_pick_job"}


def _url_name(path):
    try:
        match = resolve(path)
    except Resolver404:
        return None
    return f"{match.namespace}:{match.url_name}" if match.namespace else match.url_name


def raw(request):
    """Where this form was opened from, before checking it: the hidden field, ?next=, or the page that linked here."""
    return request.POST.get(FIELD) or request.GET.get("next") or (request.META.get("HTTP_REFERER", "") if request.method == "GET" else "")


def clean(request, url):
    """The address as a path on this site, or "" when it must not be followed."""
    if not url or not url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return ""
    parts = urlsplit(url)
    if parts.netloc and parts.netloc != request.get_host():
        return ""
    path = parts.path or ""
    if not path.startswith("/") or path == request.path:
        return ""
    name = _url_name(path)
    if name is None or name in NEVER:
        return ""
    return path + (f"?{parts.query}" if parts.query else "")


def remembered(request):
    return clean(request, raw(request))


def is_picker(path):
    return _url_name(urlsplit(path).path) in PICKERS


def after_save(request, obj):
    """Where Save goes for this record: the remembered page, the record's job for a picker, or None (the usual list)."""
    back = remembered(request)
    if back and is_picker(back):
        job_id = getattr(obj, "job_id", None)
        u = request.user
        if job_id and (u.has_perm("core.view_job") or u.has_perm("core.change_job")):
            return reverse("job_overview", args=[job_id])
        return None
    return back or None


def after_delete(request, deleted_paths):
    """Where Delete goes: the remembered page, unless it was a page of the record just deleted."""
    back = remembered(request)
    if not back or is_picker(back) or any(urlsplit(back).path.startswith(p) for p in deleted_paths):
        return None
    return back


def carry(response, request):
    """Keep the remembered page on the next form ("Save and continue editing", "Save and add another")."""
    back = remembered(request)
    if not back or not isinstance(response, HttpResponseRedirect):
        return response
    url = response["Location"]
    sep = "&" if "?" in url else "?"
    response["Location"] = f"{url}{sep}{urlencode({'next': back})}"
    return response
