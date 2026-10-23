"""Imports & cleanup > Import HCP estimates & invoices: upload a Housecall Pro report, look at what would happen, then import (core/hcp_docs.py)."""
import io

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from . import backup, hcp_docs
from . import hcp_import as hcp
from .roles import may_hcp_import

MAX_UPLOAD = 40 * 1024 * 1024
KEY = "hcp_docs_plan"


def _text(upload):
    upload.seek(0)
    raw = upload.read()
    try:
        return io.StringIO(raw.decode("utf-8-sig"), newline="")
    except UnicodeDecodeError:
        return io.StringIO(raw.decode("cp1252"), newline="")


@never_cache
def hcp_docs_import(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied
    here = reverse("hcp_docs")
    if request.method == "POST" and request.POST.get("do") == "import":
        saved = request.session.get(KEY)
        if not saved:
            messages.error(request, "That preview has expired. Upload the file again.")
            return HttpResponseRedirect(here)
        data = hcp.unpack(saved["data"])
        if saved["kind"] == "estimates":
            made = hcp_docs.apply_estimates(data["ready"])
            text = (f"{made.get('estimates', 0)} estimates imported ({made.get('accepted', 0)} accepted, {made.get('declined', 0)} declined, "
                    f"{made.get('no_answer', 0)} with no answer)")
        else:
            made = hcp_docs.apply_invoices(data["ready"], include_customer_matches=bool(request.POST.get("customer_matches")))
            text = f"{made.get('open', 0)} open invoices imported (${made.get('owed_cents', 0) / 100:,.2f} owed) and {made.get('void', 0)} voided ones"
            if made.get("skipped_customer"):
                text += f"; {made['skipped_customer']} customer-name matches left out"
        if made.get("duplicates"):
            text += f"; {made['duplicates']} were already there"
        request.session.pop(KEY, None)
        messages.success(request, text + ".")
        return HttpResponseRedirect(here)
    if request.method == "POST":
        kind = "invoices" if request.POST.get("kind") == "invoices" else "estimates"
        upload = request.FILES.get("report")
        if not upload:
            messages.error(request, "Choose the Housecall Pro report file first.")
        elif upload.size > MAX_UPLOAD:
            messages.error(request, "That file is over 40 MB.")
        else:
            try:
                if kind == "estimates":
                    rows, skipped = hcp_docs.parse_estimates(_text(upload))
                    plan = hcp_docs.make_estimate_plan(rows)
                    summary = hcp_docs.summarize_estimates(plan)
                else:
                    rows, skipped = hcp_docs.parse_invoices(_text(upload))
                    plan = hcp_docs.make_invoice_plan(rows)
                    summary = hcp_docs.summarize_invoices(plan)
            except hcp_docs.DocsFileError as exc:
                messages.error(request, str(exc))
            except UnicodeDecodeError:
                messages.error(request, "I couldn't read that file as text. Save the report as CSV and try again.")
            else:
                packed = hcp_docs.compact(plan)
                reasons = sorted(__import__("collections").Counter(r["why"] for r in plan if r["status"] == "unmatched").items(), key=lambda t: -t[1])
                request.session[KEY] = {"kind": kind, "data": hcp.pack(packed)}
                for r in packed["sample"] + packed["ready"][:15]:
                    r["dollars"] = f"{r.get('total', r.get('owed', 0)) / 100:,.2f}"
                return render(request, "core/hcp_docs.html", {**admin.site.each_context(request), "title": "Import HCP estimates & invoices", "preview": True, "kind": kind,
                                                              "summary": summary, "skipped": skipped, "reasons": reasons, "unmatched": packed["sample"], "sample": packed["ready"][:15],
                                                              "dollars": f"{(summary.get('cents') or summary.get('owed_cents') or 0) / 100:,.2f}"})
        return HttpResponseRedirect(here)
    state, _last = backup.status()
    return render(request, "core/hcp_docs.html", {**admin.site.each_context(request), "title": "Import HCP estimates & invoices", "backup_state": state, "backups_url": reverse("backups")})
