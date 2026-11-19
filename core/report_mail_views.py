"""Reports > Report emails: choose a report, how often, and who gets it (rules in core/report_mail.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import executive_summary, profit, report_mail
from .models import Employee, ReportEmail, SavedReport

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def can_see(request):
    """Used by the menu (it is handed the request) and by every page here."""
    user = request.user
    return user.is_authenticated and bool(report_mail.kinds_for(user))


def _guard(request):
    if not can_see(request):
        raise PermissionDenied


def _int(raw, lo, hi, default):
    try:
        return max(lo, min(int(raw), hi))
    except (TypeError, ValueError):
        return default


def _saved_choices(user):
    from . import report_views
    return SavedReport.objects.filter(subject__in=report_views.allowed_subjects(user)).filter(Q(shared=True) | Q(owner=user)).order_by("name")


@never_cache
def report_emails(request):
    _guard(request)
    rows = []
    for s in ReportEmail.objects.select_related("saved_report").prefetch_related("recipients"):
        when = {"daily": "every day", "weekly": f"every {WEEKDAYS[s.weekday % 7]}", "monthly": f"on day {s.month_day} of each month"}[s.frequency]
        rows.append({"s": s, "when": f"{when} at {s.send_hour % 12 or 12} {'AM' if s.send_hour < 12 else 'PM'}", "kind": dict(ReportEmail.KINDS)[s.kind], "people": ", ".join(e.name for e in s.recipients.all()) or "nobody yet"})
    can_quickstart = executive_summary.may_view(request.user) and not ReportEmail.objects.filter(kind="executive").exists()
    return render(request, "core/report_emails.html", {**admin.site.each_context(request), "title": "Report emails", "rows": rows, "can_quickstart": can_quickstart})


@require_POST
def report_email_executive(request):
    """One click: make the weekly executive summary (Monday 7 AM, to every active owner and executive with an email), switched OFF so the owner can send a test first."""
    _guard(request)
    if not executive_summary.may_view(request.user):
        raise PermissionDenied
    if ReportEmail.objects.filter(kind="executive").exists():
        messages.info(request, "The weekly executive summary is already set up.")
        return HttpResponseRedirect(reverse("report_emails"))
    s = ReportEmail.objects.create(name="Weekly executive summary", kind="executive", frequency="weekly", weekday=0, send_hour=7, enabled=False, created_by=request.user)
    people = [e for e in Employee.objects.filter(active=True).select_related("user") if e.has_role("owner", "executive") and (e.email or "").strip() and report_mail.may_see(e.user, s)]
    s.recipients.set(people)
    names = ", ".join(e.name for e in people) or "nobody yet (add people on the edit page)"
    messages.success(request, f"Made it: every Monday at 7 AM to {names}. It is switched off. Use Email me a test, then Switch on.")
    return HttpResponseRedirect(reverse("report_emails"))


@never_cache
def report_email_edit(request, pk=None):
    _guard(request)
    s = get_object_or_404(ReportEmail, pk=pk) if pk else ReportEmail(kind=report_mail.kinds_for(request.user)[0])
    kinds = [(k, v) for k, v in ReportEmail.KINDS if k in report_mail.kinds_for(request.user)]
    saved = list(_saved_choices(request.user))
    error = ""
    if request.method == "POST":
        P = request.POST
        s.name = (P.get("name") or "").strip()[:120]
        s.kind = P.get("kind") if P.get("kind") in dict(kinds) else s.kind
        s.saved_report = next((x for x in saved if str(x.pk) == P.get("saved_report")), None) if s.kind == "saved" else None
        s.period = P.get("period") if P.get("period") in dict(profit.PERIODS) else "ytd"
        s.frequency = P.get("frequency") if P.get("frequency") in dict(ReportEmail.FREQUENCIES) else "weekly"
        s.weekday, s.month_day, s.send_hour = _int(P.get("weekday"), 0, 6, 0), _int(P.get("month_day"), 1, 28, 1), _int(P.get("send_hour"), 0, 23, 7)
        picked = list(Employee.objects.filter(pk__in=[x for x in P.getlist("recipients") if x.isdigit()], active=True).select_related("user"))
        if not s.name:
            error = "Give it a name."
        elif s.kind == "saved" and not s.saved_report:
            error = "Pick which saved report to send."
        else:
            cannot = [e.name for e in picked if not report_mail.may_see(e.user, s)]
            if cannot:
                error = f"{', '.join(cannot)} cannot open this report in Topside, so it cannot be emailed to them. Pick someone else or change their role."
        if not error:
            if not s.pk:
                s.created_by = request.user
            s.save()
            s.recipients.set(picked)
            messages.success(request, "Saved. It starts off: switch it on from the list when you are ready.")
            return HttpResponseRedirect(reverse("report_emails"))
    people = []
    chosen = {str(x) for x in (request.POST.getlist("recipients") if request.method == "POST" else (s.recipients.values_list("pk", flat=True) if s.pk else []))}
    for e in Employee.objects.filter(active=True).select_related("user").order_by("name"):
        people.append({"e": e, "on": str(e.pk) in chosen, "email": bool((e.email or "").strip())})
    ctx = {**admin.site.each_context(request), "title": "Report email", "s": s, "kinds": kinds, "saved": saved, "periods": profit.PERIODS, "weekdays": list(enumerate(WEEKDAYS)),
           "hours": [(h, f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}") for h in range(24)], "people": people, "error": error, "monthdays": range(1, 29), "frequencies": ReportEmail.FREQUENCIES}
    return render(request, "core/report_email_form.html", ctx)


@require_POST
def report_email_action(request, pk):
    _guard(request)
    s = get_object_or_404(ReportEmail, pk=pk)
    do = request.POST.get("do")
    if do == "toggle":
        s.enabled = not s.enabled
        s.save(update_fields=["enabled", "updated_at"])
    elif do == "delete":
        s.delete()
        messages.success(request, "Deleted.")
    elif do in ("test", "now"):
        if not report_mail.may_see(request.user, s):
            raise PermissionDenied
        try:
            if do == "test":
                me = Employee.objects.filter(user=request.user, active=True).first()
                if not me or not (me.email or "").strip():
                    messages.error(request, "Your employee record needs an email address to send you a test.")
                    return HttpResponseRedirect(reverse("report_emails"))
                r = report_mail.send(s, only_to=[me])
            else:
                r = report_mail.send(s)
            note = f"Sent {r['sent']} email{'s' if r['sent'] != 1 else ''}." + (f" Not sent to: {', '.join(r['skipped'])}." if r["skipped"] else "")
            messages.success(request, note)
        except report_mail.Later:
            messages.error(request, "Email is not set up yet, so nothing was sent.")
    return HttpResponseRedirect(reverse("report_emails"))
