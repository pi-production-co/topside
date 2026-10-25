"""Record a payment against an invoice, with the card fee worked out for phone card payments (rules in core/card_fee.py)."""
from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import books, card_fee
from .models import Invoice, Payment


def _money(text):
    """'1,234.50' -> cents. Raises ValueError with a plain message."""
    try:
        value = Decimal(str(text or "").replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        raise ValueError("Type the amount as a number, like 1250.00.")
    if value <= 0:
        raise ValueError("The amount must be more than $0.")
    return int((value * 100).quantize(Decimal("1")))


def _dollars(cents):
    return f"{cents / 100:,.2f}"


@never_cache
def payment_new(request, pk):
    if not request.user.has_perm("core.add_payment"):
        raise PermissionDenied
    inv = get_object_or_404(Invoice.objects.select_related("job__primary_contact", "job__site"), pk=pk)
    percent = card_fee.pct()
    balance = inv.balance_cents
    error = ""
    if inv.status == Invoice.Status.VOID:
        error = "This invoice is void, so it cannot take a payment."
    form = {"method": "card" if percent else "check", "amount": _dollars(balance) if balance > 0 else "", "date": timezone.localdate().isoformat(),
            "reference": "", "fee": ""}
    if request.method == "POST" and not error:
        form = {"method": request.POST.get("method", ""), "amount": request.POST.get("amount", ""), "date": request.POST.get("date", ""),
                "reference": request.POST.get("reference", "").strip()[:100], "fee": request.POST.get("fee", "")}
        try:
            if form["method"] not in dict(Payment.Method.choices):
                raise ValueError("Choose how the customer paid.")
            amount = _money(form["amount"])
            if amount > balance:
                raise ValueError(f"That is more than the ${_dollars(max(balance, 0))} still owed on this invoice.")
            try:
                received = date.fromisoformat(form["date"])
            except ValueError:
                raise ValueError("Choose the date the payment came in.")
            books.check_open(received, "This payment")
            fee = 0
            if form["method"] == Payment.Method.CARD and percent:
                fee = _money(form["fee"]) if form["fee"].strip() not in ("", "0", "0.00") else card_fee.fee_for(amount, percent)
                if fee > amount:
                    raise ValueError("The card fee looks too big. Check the fee amount.")
        except ValueError as exc:
            error = str(exc)
        except ValidationError as exc:
            error = " ".join(exc.messages)
        else:
            pay = Payment.objects.create(invoice=inv, method=form["method"], amount_cents=amount, received_at=received,
                                         reference=form["reference"], recorded_by=request.user, fee_cents=fee)
            admin.site._registry[Invoice].log_change(request, inv, f"Payment recorded from the Record a payment page: ${_dollars(amount)}" + (f" plus ${_dollars(fee)} card fee." if fee else "."))
            text = f"Payment of ${_dollars(amount)} recorded."
            if fee:
                text += f" The customer was charged ${_dollars(amount + fee)}: ${_dollars(amount)} for the invoice plus a ${_dollars(fee)} card fee."
            messages.success(request, text)
            return HttpResponseRedirect(reverse("invoice_print", args=[inv.pk]))
    ctx = {**admin.site.each_context(request), "title": "Record a payment", "inv": inv, "form": form, "error": error, "methods": Payment.Method.choices,
           "percent": card_fee.pct_text(percent) if percent else "", "percent_raw": str(percent), "balance": _dollars(balance), "balance_cents": balance,
           "back": reverse("invoice_print", args=[inv.pk]), "job_name": inv.job.primary_contact.name}
    return render(request, "core/payment_new.html", ctx)
