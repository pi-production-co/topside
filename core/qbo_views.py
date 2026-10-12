"""Setup > Import from QuickBooks: upload a QuickBooks invoice report (CSV), review the matches, then import (see core/qbo_import.py)."""
import io
import logging

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import backup
from . import hcp_import as hcp
from . import qbo_import as qbo
from .roles import may_hcp_import

log = logging.getLogger(__name__)
MAX_UPLOAD = 40 * 1024 * 1024
SESSION_KEY = "qbo_plan"


def _context(request, **extra):
    state, _last = backup.status()
    return {**admin.site.each_context(request), "title": "Import from QuickBooks", "backup_state": state,
            "backups_url": reverse("backups"), **extra}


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
    if request.method == "POST":
        upload = request.FILES.get("report")
        mode = "purchases" if request.POST.get("mode") == "purchases" else "invoices"
        if not upload:
            messages.error(request, "Choose the QuickBooks report file first.")
        elif upload.size > MAX_UPLOAD:
            messages.error(request, "That file is over 40 MB. Export a shorter date range.")
        else:
            try:
                upload.seek(0)
                raw = upload.read()
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = raw.decode("cp1252")            # QuickBooks purchase reports use Windows text (curly quotes)
                invoices, skipped = qbo.parse(io.StringIO(text, newline=""), mode)
                plan = qbo.make_plan(invoices, mode)
            except qbo.QboFileError as exc:
                messages.error(request, str(exc))
            except UnicodeDecodeError:
                messages.error(request, "I couldn't read that file as text. Save the report as CSV (not Excel) and try again.")
            else:
                request.session[SESSION_KEY] = hcp.pack(plan)
                unmatched = [r for r in plan if r["status"] == "unmatched"][:40]
                no_balance = mode == "invoices" and bool(plan) and all(r["open"] is None for r in plan)
                context = _context(request, plan=True, purchases=mode == "purchases", summary=qbo.summarize(plan), skipped=skipped, unmatched=unmatched, no_balance=no_balance,
                                   sample=[r for r in plan if r["status"] == "ready"][:15])
                return render(request, "core/qbo_import.html", context)
        return HttpResponseRedirect(reverse("qbo_import"))
    return render(request, "core/qbo_import.html", _context(request))
