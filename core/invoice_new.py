"""
Starting a new invoice from a job (the one place invoices are made): which kind, suggested lines from the contract, saved as a draft.

Contract totals already include sales tax (they come from the accepted estimate's total), so suggested invoices carry a tax rate of 0;
the tax box is there for a supplement or a hand-priced invoice whose amounts do not include tax. Pure data layer so it can be unit-tested;
core/invoice_new_views.py holds the page.
"""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .models import Invoice, InvoiceLine

DEFAULT_DEPOSIT_PCT = 50
DEPOSIT_OVER_CENTS = 100000          # the usual deposit is asked for on jobs over $1,000; smaller jobs are invoiced whole when done
DUE_DAYS = 7
MAX_LINES = 40

HINTS = {
    "deposit": "Deposit up front, as a percent of the contract. The usual deposit is 50% on jobs over $1,000.",
    "progress": "A payment part way through the job. Type the amount; the box above says how much is still left to invoice.",
    "final": "Everything on the contract not yet invoiced.",
    "supplement": "Extra work added after the contract was signed (a supplement, or a change the customer agreed to).",
    "depreciation": "The held-back depreciation the insurance company releases after the work is done.",
}


class InvoiceFormError(Exception):
    """Something the office can fix; the message is shown on the form."""


def figures(job):
    """Contract, what is already invoiced (void ones do not count), and what is left to invoice, in cents."""
    invoiced = sum(i.total_cents for i in job.invoices.exclude(status=Invoice.Status.VOID).prefetch_related("lines"))
    contract = job.contract_total_cents or 0
    return {"contract": contract, "invoiced": invoiced, "left": max(0, contract - invoiced)}


def default_kind(job):
    if job.invoices.exclude(status=Invoice.Status.VOID).exists():
        return "final"
    contract = job.contract_total_cents or 0
    return "deposit" if contract > DEPOSIT_OVER_CENTS else ("final" if contract else "progress")


def suggest(job, kind, pct=DEFAULT_DEPOSIT_PCT):
    """Suggested lines for one kind: [{'description', 'qty', 'unit_cents'}]."""
    f = figures(job)
    if kind == "deposit" and f["contract"]:
        return [{"description": f"Deposit ({pct}%)", "qty": "1", "unit_cents": f["contract"] * pct // 100}]
    if kind == "final" and f["left"]:
        return [{"description": "Final payment, balance of contract", "qty": "1", "unit_cents": f["left"]}]
    return [{"description": {"progress": "Progress payment", "supplement": "Supplement", "depreciation": "Depreciation release"}.get(kind, ""), "qty": "1", "unit_cents": 0}]


def all_suggestions(job):
    return {k: suggest(job, k) for k, _ in Invoice.Kind.choices}


def _money(text, label):
    try:
        value = Decimal((text or "").replace("$", "").replace(",", "").strip() or "0")
    except InvalidOperation:
        raise InvoiceFormError(f"\"{text}\" is not an amount ({label}).")
    if value < 0 or value > Decimal("10000000"):
        raise InvoiceFormError(f"The amount {text} ({label}) is out of range.")
    return int((value * 100).quantize(Decimal(1)))


def parse_lines(descs, qtys, prices):
    out = []
    for n, (d, q, p) in enumerate(zip(descs, qtys, prices), 1):
        d, q, p = (d or "").strip(), (q or "").strip(), (p or "").strip()
        if not d and not p:
            continue                                   # a blank row
        if not d:
            raise InvoiceFormError(f"Line {n} has an amount but no description.")
        try:
            qty = Decimal(q or "1")
        except InvalidOperation:
            raise InvoiceFormError(f"Line {n}: \"{q}\" is not a quantity.")
        if qty <= 0 or qty > 100000:
            raise InvoiceFormError(f"Line {n}: the quantity must be more than zero.")
        out.append({"description": d[:300], "qty": qty.quantize(Decimal("0.01")), "unit_cents": _money(p, f"line {n}")})
    if not out:
        raise InvoiceFormError("Add at least one line with a description and an amount.")
    if len(out) > MAX_LINES:
        raise InvoiceFormError(f"An invoice can have at most {MAX_LINES} lines.")
    if all(ln["unit_cents"] == 0 for ln in out):
        raise InvoiceFormError("Every line is $0.00. Type the amount to charge.")
    return out


def parse_tax(text):
    text = (text or "").replace("%", "").strip()
    if not text:
        return Decimal("0")
    try:
        pct = Decimal(text)
    except InvalidOperation:
        raise InvoiceFormError(f"\"{text}\" is not a tax percent.")
    if pct < 0 or pct > 25:
        raise InvoiceFormError("The tax percent must be between 0 and 25.")
    return (pct / 100).quantize(Decimal("0.0001"))


def parse_due(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return timezone.datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise InvoiceFormError("The due date is not a date.")


def default_due():
    return timezone.localdate() + timedelta(days=DUE_DAYS)


def create(job, kind, lines, due=None, tax_rate=Decimal("0")):
    """Save a draft invoice with its lines. Nothing goes to the customer or QuickBooks until it is sent."""
    if kind not in dict(Invoice.Kind.choices):
        raise InvoiceFormError("Pick what kind of invoice this is.")
    with transaction.atomic():
        inv = Invoice.objects.create(job=job, kind=kind, status=Invoice.Status.DRAFT, due_date=due, tax_rate=tax_rate)
        for ln in lines:
            InvoiceLine.objects.create(invoice=inv, description=ln["description"], quantity=ln["qty"], unit_price_cents=ln["unit_cents"])
    return inv
