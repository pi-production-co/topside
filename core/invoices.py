"""
Printable invoices: the same branded look as estimates, with what has been paid and what is still owed.
Nothing about cost or margin is ever shown. Pure data layer (no HTML) so it can be unit-tested.
"""
from django.utils import timezone

from . import branding, pay_apps
from .estimates import _pct, _qty, money
from .models import Invoice


def number(invoice):
    return f"INV-{invoice.pk:04d}"


def _date(d):
    return f"{d:%B} {d.day}, {d.year}" if d else ""


def state(invoice, today=None):
    """paid / void / draft / overdue / due, so the page can stamp it."""
    today = today or timezone.localdate()
    if invoice.status == Invoice.Status.VOID:
        return "void"
    if invoice.status == Invoice.Status.DRAFT:
        return "draft"
    if invoice.balance_cents <= 0:
        return "paid"
    if invoice.due_date and invoice.due_date < today:
        return "overdue"
    return "due"


def build(invoice, request=None, today=None):
    invoice = Invoice.objects.select_related("job__primary_contact", "job__site").prefetch_related("lines", "payments").get(pk=invoice.pk)
    job, site, brand = invoice.job, invoice.job.site, branding.current(request)
    logo = brand.logo or brand.icon
    try:
        logo_url = logo.url if logo else ""
    except ValueError:
        logo_url = ""
    lines = [{"description": ln.description, "qty": _qty(ln.quantity), "unit": money(ln.unit_price_cents), "total": money(ln.total_cents)} for ln in invoice.lines.all()]
    payments = [{"date": _date(p.received_at), "method": p.get_method_display(), "reference": p.reference, "amount": money(p.amount_cents), "fee": money(p.fee_cents) if p.fee_cents else ""}
                for p in sorted(invoice.payments.all(), key=lambda p: (p.received_at, p.pk))]
    credit_rows = [{"id": c.pk, "number": c.number, "date": _date(c.issued_on), "reason": c.reason, "amount": money(c.amount_cents)}
                   for c in invoice.credits.filter(status="ok").order_by("issued_on", "pk")]
    sub = invoice.subtotal_cents
    when = timezone.localdate(invoice.sent_at) if invoice.sent_at else timezone.localdate(invoice.created_at)
    st = state(invoice, today)
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    return {
        "company": company, "color": brand.primary_color or branding.STOCK_COLOR, "logo_url": logo_url,
        "phone": brand.company_phone, "company_email": brand.company_email, "company_address": brand.company_address,
        "license": brand.license_number, "terms": brand.invoice_terms.strip(),
        "number": number(invoice), "kind": f"Application for payment No. {invoice.application_no}" if invoice.application_no else invoice.get_kind_display(), "date": _date(when), "due": _date(invoice.due_date),
        "customer": job.primary_contact.name, "greeting": job.primary_contact.greeting_name, "customer_phone": job.primary_contact.phone, "customer_email": job.primary_contact.email,
        "address": ", ".join(x for x in [site.address, site.city, site.state, site.zip_code] if x), "job_label": job.job_number or "",
        "lines": lines, "subtotal": money(sub), "tax_pct": _pct(invoice.tax_rate) if invoice.tax_rate else "", "tax": money(invoice.total_cents - sub),
        "total": money(invoice.total_cents), "payments": payments, "credits": credit_rows, "credit_total": money(invoice.credit_cents) if credit_rows else "", "paid": money(invoice.paid_cents), "balance": money(invoice.balance_cents),
        "state": st, "stamp": {"paid": "PAID", "void": "VOID", "draft": "DRAFT"}.get(st, ""),
        "invoice_id": invoice.pk,
        "app": pay_apps.display(invoice),
    }
