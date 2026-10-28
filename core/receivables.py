"""
Who owes us money: sent invoices with a balance, the most overdue first, each with the customer's phone and
a pre-typed reminder the person can send from their own phone or email. Drafts and voided invoices never count.
Pure data layer (no HTML) so it can be unit-tested.
"""
from django.utils import timezone

from . import branding, invoices, links
from .estimates import money
from .models import Invoice

BUCKETS = (("1-30 days late", 1, 30), ("31-60 days late", 31, 60), ("61-90 days late", 61, 90), ("Over 90 days late", 91, 10**6))
UPCOMING_DAYS = 7


def _date(d):
    return f"{d:%b} {d.day}, {d.year}" if d else ""


def _reminder(inv, balance, days_late, company):
    first = inv.job.primary_contact.greeting_name
    intro = f"Hi {first}, this is {company}." if company else f"Hi {first},"
    due = f" It was due {_date(inv.due_date)}." if days_late and inv.due_date else ""
    return (f"{intro} A friendly reminder that invoice {invoices.number(inv)} for {money(balance)} is still open.{due} "
            f"Please let us know if you have any questions. Thank you!")


def build(today=None, show="all"):
    today = today or timezone.localdate()
    brand = branding.current()
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    qs = Invoice.objects.filter(status=Invoice.Status.SENT).select_related("job__primary_contact", "job__site").prefetch_related("lines", "payments", "credits")
    overdue, upcoming, undated = [], [], []
    owed = 0
    customers = {}
    refunds_due = []
    for inv in qs:
        balance = inv.balance_cents
        if balance < 0:                                                    # credited or overpaid: we owe them money back
            c = inv.job.primary_contact
            refunds_due.append({"id": inv.pk, "number": invoices.number(inv), "customer": c.name, "contact_id": c.pk, "owed_back": money(-balance), "owed_back_cents": -balance})
        if balance <= 0:
            continue
        owed += balance
        due = inv.due_date
        days_late = (today - due).days if due and due < today else 0
        c = inv.job.primary_contact
        paid_dates = [p.received_at for p in inv.payments.all()]
        subject = f"Invoice {invoices.number(inv)}" + (f" from {company}" if company else "")
        text = _reminder(inv, balance, days_late, company)
        cust = customers.setdefault(c.pk, {"contact_id": c.pk, "customer": c.name, "cents": 0, "overdue_cents": 0, "count": 0})
        cust["cents"] += balance
        cust["count"] += 1
        if days_late:
            cust["overdue_cents"] += balance
        row = {
            "contact_id": c.pk, "id": inv.pk, "number": invoices.number(inv), "job_id": inv.job_id, "job": inv.job.job_number or "", "customer": c.name,
            "phone": c.phone, "email": c.email, "address": inv.job.site.address,
            "balance_cents": balance, "balance": money(balance), "total": money(inv.total_cents),
            "partly_paid": balance < inv.total_cents, "due": _date(due), "days_late": days_late, "kind": inv.get_kind_display(),
            "last_payment": _date(max(paid_dates)) if paid_dates else "", "message": text,
            "text_link": links.sms_with(c.phone, text) if not c.sms_opt_out else "",
            "mail_link": links.mail_with(c.email, subject, text),
        }
        if days_late:
            overdue.append(row)
        elif due and (due - today).days <= UPCOMING_DAYS:
            row["due_in"] = (due - today).days
            upcoming.append(row)
        elif due:
            continue                                                       # not due for a while: not a worry yet
        else:
            undated.append(row)
    overdue.sort(key=lambda r: (-r["days_late"], -r["balance_cents"]))
    upcoming.sort(key=lambda r: (r["due_in"], -r["balance_cents"]))
    undated.sort(key=lambda r: -r["balance_cents"])
    aging = []
    for label, lo, hi in BUCKETS:
        rows = [r for r in overdue if lo <= r["days_late"] <= hi]
        aging.append({"label": label, "count": len(rows), "total": money(sum(r["balance_cents"] for r in rows)), "cents": sum(r["balance_cents"] for r in rows)})
    total = sum(r["balance_cents"] for r in overdue)
    by_customer = sorted(customers.values(), key=lambda x: (-x["overdue_cents"], -x["cents"]))
    for x in by_customer:
        x["total"], x["overdue"] = money(x["cents"]), money(x["overdue_cents"])
    refunds_due.sort(key=lambda r: -r["owed_back_cents"])
    if show == "overdue":
        upcoming, undated = [], []
    return {
        "overdue": overdue, "upcoming": upcoming, "undated": undated, "aging": aging,
        "overdue_total": money(total), "overdue_count": len(overdue), "show": show, "today": today,
        "owed_total": money(owed), "not_due_total": money(owed - total), "by_customer": by_customer, "refunds_due": refunds_due,
        "refunds_due_total": money(sum(r["owed_back_cents"] for r in refunds_due)),
    }
