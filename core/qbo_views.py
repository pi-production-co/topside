"""Setup > Import from QuickBooks: upload a QuickBooks invoice report (CSV), review the matches, then import (see core/qbo_import.py)."""
import datetime
import io
import logging

from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import backup, qbo_api
from . import hcp_import as hcp
from . import qbo_detail
from .demo import qbo as demo_qbo
from . import qbo_import as qbo
from .models import BrandSettings, Job, QboConnection
from .roles import may_hcp_import, may_profit

log = logging.getLogger(__name__)
MAX_UPLOAD = 40 * 1024 * 1024
SESSION_KEY = "qbo_plan"


def _read_text(upload):
    upload.seek(0)
    raw = upload.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")            # QuickBooks reports can use Windows text (curly quotes)
    return io.StringIO(text, newline="")


def _context(request, **extra):
    state, _last = backup.status()
    demo = [{"label": label, "help": text, "url": reverse("qbo_sample", args=[key])} for key, label, text, _f in demo_qbo.SAMPLES] if settings.DEMO_MODE else []
    return {**admin.site.each_context(request), "title": "Import from QuickBooks", "backup_state": state,
            "backups_url": reverse("backups"), "demo_samples": demo, "qbo_ready": QboConnection.current().status == QboConnection.Status.CONNECTED and not settings.DEMO_MODE,
            "qbo_needs_reconnect": QboConnection.current().status == QboConnection.Status.RECONNECT, "connection_url": reverse("qbo_connection"),
            "since_default": (timezone.localdate() - datetime.timedelta(days=365)).isoformat(), **extra}


def qbo_sample(request, name):
    """DEMO COPY ONLY: a fictional report in QuickBooks' own layout, built from the demo's jobs, to upload during a demo."""
    sample = next((x for x in demo_qbo.SAMPLES if x[0] == name), None)
    if not settings.DEMO_MODE or not sample:
        raise Http404
    if not may_hcp_import(request.user):
        raise PermissionDenied
    resp = HttpResponse(sample[3](), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="sample-{name}.csv"'
    return resp


def _preview(request, mode, plan, skipped, open_info=None, owed=None):
    """Keep the plan in the session and show what would happen. Used for uploaded files and for data pulled through the connection."""
    request.session[SESSION_KEY] = hcp.pack(plan)
    unmatched = [r for r in plan if r["status"] == "unmatched"][:40]
    no_balance = mode == "invoices" and bool(plan) and all(r["open"] is None for r in plan)
    for r in plan:
        r["open_dollars"] = f"{r['open'] / 100:,.2f}" if r.get("open") is not None else ""
    ready_numbers = {r["number"] for r in plan if r["status"] == "ready"}
    context = _context(request, plan=True, purchases=mode == "purchases", jobcost=mode == "jobcost", estimates_mode=mode == "estimates",
                       outcomes=qbo.count_outcomes(plan) if mode == "estimates" else None, summary=qbo.summarize(plan), skipped=skipped, unmatched=unmatched,
                       no_balance=no_balance, open_info=open_info, open_missing=[n for n in (owed or {}) if n not in ready_numbers][:30] if open_info else [],
                       sample=[r for r in plan if r["status"] == "ready"][:15])
    return render(request, "core/qbo_import.html", context)


def _pull(request):
    """Estimates or invoices straight from the connected QuickBooks (core/qbo_api.py), then the same preview as a file."""
    kind = "estimates" if request.POST.get("kind") == "estimates" else "invoices"
    try:
        since = datetime.date.fromisoformat(request.POST.get("since", "")) if request.POST.get("since") else timezone.localdate() - datetime.timedelta(days=365)
    except ValueError:
        since = timezone.localdate() - datetime.timedelta(days=365)
    try:
        items = qbo_api.query_all("Estimate" if kind == "estimates" else "Invoice", where=f"TxnDate >= '{since.isoformat()}'", order="TxnDate")
        rows, skipped = qbo.rows_from_api(items, kind)
        plan = qbo.make_plan(rows, kind)
        if kind == "estimates":
            qbo.decide_estimates([r for r in plan if r["status"] == "ready"])
    except qbo_api.QboError as exc:
        messages.error(request, str(exc) + (f" (intuit_tid {exc.tid})" if exc.tid else ""))
        return HttpResponseRedirect(reverse("qbo_import"))
    info = None
    if kind == "invoices":
        owing = [r for r in plan if (r.get("open") or 0) > 0]
        info = {"invoices_n": len(owing), "owed_cents": sum(r["open"] for r in owing), "unapplied_n": 0, "api": True}
    return _preview(request, kind, plan, skipped, info, {})


@never_cache
def qbo_import(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied
    if request.method == "POST" and request.POST.get("do") == "import":
        packed = request.session.get(SESSION_KEY)
        if not packed:
            messages.error(request, "That preview has expired. Upload the file again.")
            return HttpResponseRedirect(reverse("qbo_import"))
        plan = hcp.unpack(packed)
        made = qbo.apply(plan, include_customer_matches=bool(request.POST.get("customer_matches")),
                         record_payments=bool(request.POST.get("payments")))
        request.session.pop(SESSION_KEY, None)
        if "estimates" in made or (made and plan and plan[0].get("mode") == "estimates"):
            bits = [f"{made.get('estimates', 0)} estimates imported ({made.get('accepted', 0)} accepted, {made.get('declined', 0)} declined, "
                    f"{made.get('sent', 0)} still waiting, {made.get('no_answer', 0)} with no answer)"]
        elif "jobs" in made:
            bits = [f"QuickBooks cost set on {made['jobs']} jobs (${made['cents'] / 100:,.2f} in all)"]
        else:
            bits = [f"{made.get('orders', 0)} purchase orders and bills with {made.get('lines', 0)} lines imported" if "orders" in made
                else f"{made.get('invoices', 0)} invoices with {made.get('lines', 0)} lines imported"]
        if made.get("payments"):
            bits.append(f"{made['payments']} payments recorded")
        if made.get("skipped_customer"):
            bits.append(f"{made['skipped_customer']} customer-name matches left out")
        if made.get("duplicates"):
            bits.append(f"{made['duplicates']} already there")
        messages.success(request, ". ".join(bits) + ".")
        return HttpResponseRedirect(reverse("qbo_import"))
    if request.method == "POST" and request.POST.get("do") == "pull":
        return _pull(request)
    if request.method == "POST":
        upload = request.FILES.get("report")
        mode = request.POST.get("mode") if request.POST.get("mode") in ("purchases", "jobcost", "estimates") else "invoices"
        if not upload:
            messages.error(request, "Choose the QuickBooks report file first.")
        elif upload.size > MAX_UPLOAD:
            messages.error(request, "That file is over 40 MB. Export a shorter date range.")
        else:
            try:
                invoices, skipped = (qbo.parse_jobcost(_read_text(upload)) if mode == "jobcost" else qbo.parse_estimates(_read_text(upload)) if mode == "estimates"
                                     else qbo.parse(_read_text(upload), mode))
                plan = qbo.make_plan(invoices, mode)
                if mode == "estimates":
                    qbo.decide_estimates([r for r in plan if r["status"] == "ready"])
                open_upload = request.FILES.get("open_report") if mode == "invoices" else None
                open_info = None
                if open_upload:
                    if open_upload.size > MAX_UPLOAD:
                        raise qbo.QboFileError("The open invoices file is over 40 MB.")
                    owed, open_info = qbo.parse_open(_read_text(open_upload))
                    qbo.apply_open(plan, owed)
            except qbo.QboFileError as exc:
                messages.error(request, str(exc))
            except UnicodeDecodeError:
                messages.error(request, "I couldn't read that file as text. Save the report as CSV (not Excel) and try again.")
            else:
                return _preview(request, mode, plan, skipped, open_info, owed if open_info else {})
        return HttpResponseRedirect(reverse("qbo_import"))
    return render(request, "core/qbo_import.html", _context(request))


DETAIL_KEY = "qbo_job_detail"


def _money_text(cents):
    return f"-${abs(cents) / 100:,.2f}" if cents < 0 else f"${cents / 100:,.2f}"


@never_cache
def qbo_job_detail(request, pk):
    """Job page > Add QuickBooks detail: upload that job's Job Profitability Detail report and split its cost into pieces."""
    job = Job.objects.select_related("primary_contact").filter(pk=pk).first()
    if not job:
        raise Http404
    if not (may_profit(request.user) and request.user.has_perm("core.change_job")):
        raise PermissionDenied
    here = reverse("qbo_job_detail", args=[job.pk])
    if request.method == "POST" and request.POST.get("do") == "clear":
        Job.objects.filter(pk=job.pk).update(qbo_cost_cents=None, qbo_cost_as_of=None, qbo_detail=None)
        messages.success(request, "QuickBooks cost removed. This job's cost is what Topside adds up again.")
        return HttpResponseRedirect(here)
    if request.method == "POST" and request.POST.get("do") == "save":
        saved = request.session.get(DETAIL_KEY)
        if not saved or saved.get("job") != job.pk:
            messages.error(request, "That preview has expired. Upload the file again.")
            return HttpResponseRedirect(here)
        d = saved["detail"]
        Job.objects.filter(pk=job.pk).update(qbo_cost_cents=d["cost"], qbo_cost_as_of=timezone.localdate(), qbo_detail={k: d[k] for k in ("materials", "subs", "labor", "fees", "other", "revenue", "fee_revenue")})
        request.session.pop(DETAIL_KEY, None)
        messages.success(request, f"Saved: this job's cost is now {_money_text(d['cost'])} from QuickBooks, split into its pieces.")
        return HttpResponseRedirect(reverse("job_overview", args=[job.pk]))
    detail = None
    if request.method == "POST":
        upload = request.FILES.get("report")
        if not upload:
            messages.error(request, "Choose the QuickBooks report file first.")
        elif upload.size > MAX_UPLOAD:
            messages.error(request, "That file is over 40 MB.")
        else:
            try:
                detail = qbo_detail.parse(_read_text(upload))
            except qbo.QboFileError as exc:
                messages.error(request, str(exc))
            else:
                request.session[DETAIL_KEY] = {"job": job.pk, "detail": detail}
    counted = BrandSettings.objects.filter(pk=1).values_list("card_fees_in_margin", flat=True).first() or False
    rows = []
    if detail:
        net = detail["cost"] if counted else detail["cost"] - detail["fees"]
        rows = [("Materials (P.O. items, tax, delivery)", detail["materials"]), ("Subcontractors", detail["subs"]), ("In-house payroll", detail["labor"]),
                ("Credit card fees", detail["fees"]), ("Other", detail["other"])]
        rows = [(label, _money_text(c)) for label, c in rows]
    context = {**admin.site.each_context(request), "title": "QuickBooks job detail", "job": job, "here": here, "overview": reverse("job_overview", args=[job.pk]),
               "detail": detail, "rows": rows, "counted": counted, "branding_url": reverse("admin:core_brandsettings_changelist"),
               "cost_text": _money_text(detail["cost"]) if detail else "", "net_text": _money_text(net) if detail else "",
               "contract_text": _money_text(job.contract_total_cents), "margin_text": _money_text(job.contract_total_cents - net) if detail else "",
               "fee_revenue_text": _money_text(detail["fee_revenue"]) if detail else "",
               "current": _money_text(job.qbo_cost_cents) if job.qbo_cost_cents is not None else "", "has_split": bool(job.qbo_detail)}
    return render(request, "core/qbo_job_detail.html", context)
