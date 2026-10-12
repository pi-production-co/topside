"""Setup > Pull payments from QuickBooks: preview what QuickBooks has, then save (rules in core/qbo_payments.py). Owners only."""
import datetime

from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import qbo_api, qbo_payments
from .models import Invoice, QboConnection
from .roles import may_hcp_import

SESSION_KEY = "qbo_payments_plan"


def _money(cents):
    return f"${cents / 100:,.2f}"


@never_cache
def qbo_payments_page(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied
    here = reverse("qbo_payments")
    connected = QboConnection.current().status == QboConnection.Status.CONNECTED and not settings.DEMO_MODE
    default_since = timezone.localdate() - datetime.timedelta(days=90)
    if request.method == "POST" and connected and request.POST.get("do") == "save":
        rows = request.session.get(SESSION_KEY)
        if not rows:
            messages.error(request, "That preview has expired. Pull again.")
            return HttpResponseRedirect(here)
        made = qbo_payments.apply(rows, request.user)
        request.session.pop(SESSION_KEY, None)
        bits = [f"{made.get('payments', 0)} payments saved ({_money(made.get('cents', 0))})"]
        if made.get("replaced"):
            bits.append(f"{made['replaced']} estimated payments replaced")
        if made.get("duplicates"):
            bits.append(f"{made['duplicates']} already there")
        messages.success(request, ". ".join(bits) + ".")
        return HttpResponseRedirect(here)
    plan, summary, skipped, since = None, None, None, default_since
    if request.method == "POST" and connected and request.POST.get("do") == "pull":
        try:
            since = datetime.date.fromisoformat(request.POST.get("since", "")) if request.POST.get("since") else default_since
        except ValueError:
            since = default_since
        try:
            pays, docs = qbo_payments.fetch(since)
        except qbo_api.QboError as exc:
            messages.error(request, str(exc) + (f" (intuit_tid {exc.tid})" if exc.tid else ""))
            return HttpResponseRedirect(here)
        plan, skipped = qbo_payments.build(pays, docs)
        request.session[SESSION_KEY] = plan
        summary = qbo_payments.summarize(plan)
    shown = []
    if plan:
        invoices = {i.pk: i for i in Invoice.objects.filter(pk__in={r["invoice"] for r in plan if r["invoice"]}).select_related("job__primary_contact")}
        for r in plan[:300]:
            inv = invoices.get(r["invoice"])
            shown.append({**r, "dollars": _money(r["amount"]), "topside": inv.job.primary_contact.name if inv else "", "method_label": dict(qbo_payments.Payment.Method.choices).get(r["method"], r["method"])})
    parts = [f"{v} {k}" for k, v in (skipped or {}).items() if k != "unapplied cents"]
    if (skipped or {}).get("unapplied cents"):
        parts.append(f"{_money(skipped['unapplied cents'])} of unapplied money")
    context = {**admin.site.each_context(request), "skipped_text": "; ".join(parts), "title": "Pull payments from QuickBooks", "connected": connected, "demo": settings.DEMO_MODE,
               "connection_url": reverse("qbo_connection"), "import_url": reverse("qbo_import"), "since": since.isoformat(), "plan": plan is not None,
               "rows": shown, "more": max(0, len(plan or []) - 300), "summary": summary,
               "ready_dollars": _money(summary["ready_cents"]) if summary else ""}
    return render(request, "core/qbo_payments.html", context)
