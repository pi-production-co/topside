"""Accounting > QuickBooks link: the Web Connector's door (/qbd/service/) and the owner's setup and status page. Rules in core/qbd.py."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count
from django.http import HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt

from . import qbd, qbd_match, qbd_settings
from .models import QbdJob, QbdRecord


@csrf_exempt
def service(request):
    """Answers the Web Connector. No sign-in cookie here: it proves itself with its own username and password inside the conversation."""
    if request.method in ("GET", "HEAD"):
        # The Web Connector first does a plain GET of this address to check the site's certificate; refusing it (405) stops it adding the app.
        # Nothing about the setup is revealed here.
        return HttpResponse("Topside QuickBooks link. This address is for the QuickBooks Web Connector.", content_type="text/plain")
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    try:
        out = qbd.soap_call(request.body)
    except qbd.QbdError:
        return HttpResponse("Bad request.", status=400, content_type="text/plain")
    return HttpResponse(out, content_type="text/xml; charset=utf-8")


def _base(request):
    return "https://" + request.get_host()


def qwc_download(request):
    if not request.user.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    resp = HttpResponse(qbd.qwc_file(_base(request)), content_type="application/octet-stream")
    resp["Content-Disposition"] = 'attachment; filename="Topside.qwc"'
    return resp


def link_page(request):
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")
    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        act = request.POST.get("action")
        try:
            if act == "password":
                pw = qbd.reset_password(u)
                messages.success(request, f"New Web Connector password (shown once, copy it now): {pw}")
            elif act == "settings":
                hours = request.POST.get("refresh_hours", "")
                qbd.save_settings(u, username=request.POST.get("username", ""), enabled=bool(request.POST.get("enabled")), read_only=bool(request.POST.get("read_only")),
                                  company_file=request.POST.get("company_file", ""), writes_allowed=bool(request.POST.get("writes_allowed")),
                                  refresh_hours=int(hours) if hours.isdigit() else -1)
                messages.success(request, "Saved.")
            elif act == "new_ids":
                qbd.new_ids(u)
                messages.success(request, "New IDs made. Download Topside.qwc again; the old file will no longer match.")
            elif act == "clear":
                n = qbd.clear_waiting(u)
                messages.success(request, f"Cleared {n} waiting request{'s' if n != 1 else ''}.") if n else messages.info(request, "Nothing was waiting.")
            elif act == "check":
                qbd.enqueue_reads(u)
                messages.success(request, "Queued. The Web Connector picks it up on its next run (or press Update Selected in the Web Connector).")
            else:
                raise ValidationError("Unknown action.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        return HttpResponseRedirect(reverse("qbd_link"))
    lk = qbd.link()
    counts = dict(QbdRecord.objects.values_list("kind").annotate(n=Count("id")))
    return render(request, "core/qbd_link.html", {
        **admin.site.each_context(request), "title": "QuickBooks link", "lk": lk, "manage": manage, "jobs": QbdJob.objects.order_by("-id")[:25],
        "counts": [(qbd.LABELS[k], counts.get(r, 0)) for k, r in (("accounts", "account"), ("customers", "customer"), ("vendors", "vendor"), ("items", "item"))],
        "base": _base(request), "waiting": qbd.pending(), "refresh_choices": qbd.REFRESH_CHOICES, "writes_open": qbd.writes_open(lk),
    })


def settings_page(request):
    """Pick which QuickBooks items and accounts Topside will use. Everyone who can see the link page may look; the owner saves."""
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")
    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        try:
            n = qbd_settings.save(u, request.POST)
            messages.success(request, f"Saved ({n} change{'s' if n != 1 else ''}).") if n else messages.info(request, "Nothing changed.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        return HttpResponseRedirect(reverse("qbd_settings"))
    return render(request, "core/qbd_settings.html", {**admin.site.each_context(request), "title": "QuickBooks items and accounts", "manage": manage, "fields": qbd_settings.options(),
                                                     "missing": qbd_settings.missing(), "has_lists": QbdRecord.objects.filter(kind__in=("item", "account")).exists()})


def match_page(request):
    """Review which QuickBooks record each live Topside customer and job is. Owner decides; everyone who can see the link page may look."""
    u = request.user
    if not u.has_perm("core.view_qbdjob"):
        raise PermissionDenied
    manage = u.has_perm("core.change_qbdlink")
    if request.method == "POST":
        if not manage:
            raise PermissionDenied
        act = request.POST.get("action")
        try:
            if act == "run":
                s = qbd_match.run(u)
                messages.success(request, f"Matched {s['customers']} customers, {s['jobs']} jobs and {s['vendors']} vendors by exact name; "
                                          f"{s['customers_suggested'] + s['jobs_suggested'] + s['vendors_suggested']} suggestions are waiting for you.")
            elif act in ("yes", "no"):
                qbd_match.decide(int(request.POST.get("match") or 0), act == "yes", u)
            elif act == "yes_close":
                n = 0
                for m in qbd_match.QbdMatch.objects.filter(confirmed=False, rejected=False, how="close"):
                    qbd_match.decide(m.pk, True, u)
                    n += 1
                messages.success(request, f"Confirmed {n} that only differ by punctuation or spacing.")
            else:
                raise ValidationError("Unknown action.")
        except (ValidationError, qbd_match.MatchError) as e:
            messages.error(request, " ".join(getattr(e, "messages", None) or [str(e)]))
        except qbd_match.QbdMatch.DoesNotExist:
            messages.error(request, "That suggestion is gone.")
        return HttpResponseRedirect(reverse("qbd_match"))
    rv = qbd_match.review()
    return render(request, "core/qbd_match.html", {**admin.site.each_context(request), "title": "Match to QuickBooks", "manage": manage, **rv,
                                                  "has_lists": QbdRecord.objects.filter(kind="customer").exists(), "no_match_shown": rv["customers_no_match"][:200], "jobs_no_match_shown": rv["jobs_no_match"][:200]})
