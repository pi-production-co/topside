"""Credit memos and refunds on an invoice (accounting B1): Issue a credit, Refund the customer, Void a credit. Rules live in core/credits.py."""
from datetime import date

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import bills, books, credits
from .estimates import money
from .models import CreditMemo, Invoice, Payment


def _date(text, what):
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"Choose {what}.")


def _invoice(request, pk):
    if not request.user.has_perm("core.add_creditmemo"):
        raise PermissionDenied
    return get_object_or_404(Invoice.objects.select_related("job__primary_contact"), pk=pk)


@never_cache
def credit_new(request, pk):
    inv = _invoice(request, pk)
    room = credits.creditable_cents(inv)
    error = "Credits can only be issued on a sent invoice." if inv.status != Invoice.Status.SENT else ("This invoice is already fully credited." if room <= 0 else "")
    form = {"amount": "", "date": timezone.localdate().isoformat(), "reason": ""}
    if request.method == "POST" and not error:
        form = {k: request.POST.get(k, "").strip() for k in ("amount", "date", "reason")}
        try:
            memo = credits.issue(request.user, inv, amount_cents=bills.to_cents(form["amount"]), issued_on=_date(form["date"], "the date of the credit"), reason=form["reason"])
        except ValidationError as exc:
            error = " ".join(exc.messages)
        else:
            messages.success(request, f"Credit {memo.number} of {money(memo.amount_cents)} issued.")
            return HttpResponseRedirect(reverse("invoice_print", args=[inv.pk]))
    ctx = {**admin.site.each_context(request), "title": "Issue a credit", "inv": inv, "form": form, "error": error, "room": money(room), "owed": money(inv.balance_cents),
           "back": reverse("invoice_print", args=[inv.pk]), "customer": inv.job.primary_contact.name, "locked_through": books.locked_through(), "ok": not (inv.status != Invoice.Status.SENT or room <= 0)}
    return render(request, "core/credit_new.html", ctx)


@never_cache
def refund_new(request, pk):
    inv = _invoice(request, pk)
    owed_back = credits.refundable_cents(inv)
    error = "Nothing is owed back to this customer on this invoice." if owed_back <= 0 else ""
    form = {"method": "check", "amount": f"{owed_back / 100:.2f}" if owed_back > 0 else "", "date": timezone.localdate().isoformat(), "reference": ""}
    if request.method == "POST" and not error:
        form = {k: request.POST.get(k, "").strip() for k in ("method", "amount", "date", "reference")}
        try:
            credits.refund(request.user, inv, amount_cents=bills.to_cents(form["amount"]), method=form["method"],
                           paid_on=_date(form["date"], "the date it was paid back"), reference=form["reference"])
        except ValidationError as exc:
            error = " ".join(exc.messages)
        else:
            messages.success(request, f"Refund of {form['amount']} recorded.")
            return HttpResponseRedirect(reverse("invoice_print", args=[inv.pk]))
    methods = [(v, l) for v, l in Payment.Method.choices if v in credits.REFUND_METHODS]
    ctx = {**admin.site.each_context(request), "title": "Refund the customer", "inv": inv, "form": form, "error": error, "owed_back": money(owed_back), "methods": methods,
           "back": reverse("invoice_print", args=[inv.pk]), "customer": inv.job.primary_contact.name, "locked_through": books.locked_through(), "ok": owed_back > 0}
    return render(request, "core/refund_new.html", ctx)


def credit_void(request, pk):
    memo = get_object_or_404(CreditMemo.objects.select_related("invoice"), pk=pk)
    if request.method == "POST":
        try:
            credits.void(memo, request.user, request.POST.get("reason", ""))
            messages.success(request, f"Credit {memo.number} is void and the invoice owes that money again.")
        except PermissionDenied:
            raise
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
    return HttpResponseRedirect(reverse("invoice_print", args=[memo.invoice_id]))
