"""Accounting > Month close, Opening balances, General ledger, Accountant package (rules in core/close.py, core/opening.py, core/financials.py, core/accountant_export.py)."""
from datetime import date, timedelta

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from . import accountant_export, books, close, financial_views, financials, opening, posting
from .models import Account, ChangeLog


def _msg(request, exc):
    messages.error(request, " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc))


def close_page(request):
    u = request.user
    if not u.has_perm("core.view_monthclose"):
        raise PermissionDenied
    if request.method == "POST":
        try:
            end = date.fromisoformat(request.POST.get("month", ""))
            act = request.POST.get("action")
            if act == "close":
                close.close(u, end, acknowledged=bool(request.POST.get("ack")), note=request.POST.get("note", ""))
                messages.success(request, f"{end:%B %Y} is closed. Nothing dated in it can be changed now.")
            elif act == "reopen":
                close.reopen(u, end)
                messages.success(request, f"{end:%B %Y} is open again.")
            elif act == "signoff":
                close.sign_off(u, end, request.POST.get("note", ""))
                messages.success(request, f"{end:%B %Y} is signed off.")
            else:
                raise ValidationError("Unknown action.")
        except (ValueError, ValidationError) as e:
            _msg(request, e)
        return HttpResponseRedirect(reverse("month_close"))
    nxt = close.next_to_close()
    locked = books.locked_through()
    return render(request, "core/month_close.html", {
        **admin.site.each_context(request), "title": "Month close", "months": close.months(), "next": nxt, "checks": close.checks(nxt) if nxt else [],
        "locked": locked, "can_close": u.has_perm("core.add_monthclose"), "can_reopen": u.has_perm("core.delete_monthclose"), "can_sign": u.has_perm("core.change_monthclose"),
        "on": posting.is_on(),
    })


def opening_page(request):
    u = request.user
    if not u.has_perm("core.view_account"):
        raise PermissionDenied
    can = u.has_perm("core.delete_account")
    s = posting.start()
    ctx = {**admin.site.each_context(request), "title": "Opening balances", "can_post": can, "start": s, "on": posting.is_on(), "standing": opening.standing(), "preview": None}
    if request.method == "POST":
        if not can:
            raise PermissionDenied
        text = ""
        f = request.FILES.get("file")
        if f:
            if f.size > 1_000_000:
                messages.error(request, "That file is too large.")
                return HttpResponseRedirect(reverse("opening_balances"))
            text = f.read().decode("utf-8-sig", errors="replace")
        else:
            text = request.POST.get("text", "")
        try:
            day = date.fromisoformat(request.POST.get("day", ""))
        except ValueError:
            day = None
        if request.POST.get("action") == "post":
            try:
                if day is None:
                    raise ValidationError("Enter the as-of date.")
                e = opening.post(u, day, text)
                messages.success(request, f"Posted {e.number}.")
                return HttpResponseRedirect(reverse("opening_balances"))
            except ValidationError as ex:
                _msg(request, ex)
        if text.strip():
            ctx["preview"] = opening.preview(text)
            ctx["text"], ctx["day"] = text, request.POST.get("day", "")
    elif s:
        ctx["day"] = (s - timedelta(days=1)).isoformat()
    return render(request, "core/opening_balances.html", ctx)


def general_ledger_page(request):
    financial_views._need(request.user)
    first, last, name = financial_views._range(request, default="this_month")
    acct = Account.objects.filter(pk=request.GET.get("account") or 0).first()
    rep = financials.general_ledger(first, last, acct)
    if request.GET.get("csv"):
        return financial_views._csv(financials.general_ledger_csv(rep), "general-ledger", last)
    return render(request, "core/general_ledger.html", {
        **admin.site.each_context(request), "title": "General ledger", "rep": rep, "first": first, "last": last, "preset": name, "presets": financial_views.PRESETS,
        "account": acct, "accounts": Account.objects.filter(active=True).order_by("code", "name"), "on": posting.is_on(),
    })


def export_page(request):
    u = request.user
    if not u.has_perm("core.view_journalentry"):
        raise PermissionDenied
    first, last, name = financial_views._range(request, default="last_year")
    if request.GET.get("download"):
        data = accountant_export.build(first, last)
        ChangeLog.objects.create(user=u, who=(u.get_full_name() or u.get_username())[:150], action=ChangeLog.Action.CHANGED, model="books", label="Accounting package",
                                 object_repr=f"{first.isoformat()} to {last.isoformat()}", changes=[{"field": "Note", "old": "", "new": "Downloaded the accounting package."}])
        resp = HttpResponse(data, content_type="application/zip")
        resp["Content-Disposition"] = f'attachment; filename="topside-accounting-{first:%Y%m%d}-{last:%Y%m%d}.zip"'
        return resp
    return render(request, "core/accountant_export.html", {**admin.site.each_context(request), "title": "Accountant package", "first": first, "last": last, "preset": name, "presets": financial_views.PRESETS, "on": posting.is_on()})
