"""
Customer statements (accounting B2): everything one customer owes, across all their jobs, with age buckets, recent payments and credits.
Open items only (sent invoices with a balance), plus a credit balance if they are owed money back. Pure data layer; the page is core/statement_views.py.
"""
from datetime import timedelta

from django.utils import timezone

from . import branding, invoices, links
from .estimates import money
from .models import Invoice

BUCKETS = (("Current", None, None), ("1-30 days late", 1, 30), ("31-60 days late", 31, 60), ("61-90 days late", 61, 90), ("Over 90 days late", 91, 10**6))
RECENT_DAYS = 90


def _d(d):
    return f"{d:%b} {d.day}, {d.year}" if d else ""


def build(contact, today=None):
    today = today or timezone.localdate()
    brand = branding.current()
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    invs = list(Invoice.objects.filter(status=Invoice.Status.SENT, job__primary_contact=contact).select_related("job__site")
                .prefetch_related("lines", "payments", "credits").order_by("due_date", "pk"))
    open_rows, credit_rows, recent = [], [], []
    cutoff = today - timedelta(days=RECENT_DAYS)
    for inv in invs:
        bal = inv.balance_cents
        days_late = (today - inv.due_date).days if inv.due_date and inv.due_date < today else 0
        if bal > 0:
            open_rows.append({"id": inv.pk, "number": invoices.number(inv), "kind": inv.get_kind_display(), "job": inv.job.job_number or "", "address": inv.job.site.address,
                              "date": _d(timezone.localdate(inv.sent_at) if inv.sent_at else timezone.localdate(inv.created_at)), "due": _d(inv.due_date), "days_late": days_late,
                              "total": money(inv.total_cents), "balance_cents": bal, "balance": money(bal)})
        elif bal < 0:
            credit_rows.append({"number": invoices.number(inv), "owed_back": money(-bal), "owed_back_cents": -bal})
        for p in inv.payments.all():
            if p.received_at >= cutoff:
                recent.append({"date": p.received_at, "text": f"{'Refund' if p.amount_cents < 0 else 'Payment'} on {invoices.number(inv)} ({p.get_method_display()})", "amount_cents": p.amount_cents})
        for c in inv.credits.all():
            if c.status == "ok" and c.issued_on >= cutoff:
                recent.append({"date": c.issued_on, "text": f"Credit {c.number} on {invoices.number(inv)}: {c.reason}", "amount_cents": c.amount_cents})
    recent.sort(key=lambda r: r["date"], reverse=True)
    for r in recent:
        r["when"], r["amount"] = _d(r["date"]), money(r["amount_cents"])
    aging = []
    for label, lo, hi in BUCKETS:
        rows = [r for r in open_rows if (r["days_late"] == 0 if lo is None else lo <= r["days_late"] <= hi)]
        cents = sum(r["balance_cents"] for r in rows)
        aging.append({"label": label, "count": len(rows), "cents": cents, "total": money(cents)})
    due = sum(r["balance_cents"] for r in open_rows)
    overdue = sum(r["balance_cents"] for r in open_rows if r["days_late"])
    text = (f"Hi {contact.greeting_name}, this is {company}. " if company else f"Hi {contact.greeting_name}, ") + \
        f"Your account balance is {money(due)}" + (f", of which {money(overdue)} is past due" if overdue else "") + ". Please let us know if you have any questions. Thank you!"
    subject = "Account statement" + (f" from {company}" if company else "")
    return {
        "customer": contact.name, "contact_id": contact.pk, "today": _d(today), "company": company, "color": brand.primary_color or branding.STOCK_COLOR,
        "phone": brand.company_phone, "company_email": brand.company_email, "company_address": brand.company_address,
        "open": open_rows, "credits": credit_rows, "recent": recent, "aging": aging,
        "due_cents": due, "due": money(due), "overdue_cents": overdue, "overdue": money(overdue),
        "credit_back": money(sum(r["owed_back_cents"] for r in credit_rows)) if credit_rows else "",
        "text_link": links.sms_with(contact.phone, text) if contact.phone and not contact.sms_opt_out else "",
        "mail_link": links.mail_with(contact.email, subject, text) if contact.email else "", "message": text,
        "terms": brand.invoice_terms.strip(),
    }
