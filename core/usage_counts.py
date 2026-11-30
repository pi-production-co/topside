"""
How much each kind of record is actually used, as plain totals (r370), to decide what QuickBooks Desktop should take next.

`manage.py usage_counts` prints these, so they can be read on the web host (Render > the web service > Shell) and pasted into a chat or an email.
Only counts are shown: never a name, address, amount, note or any other content of a record, so the output is safe to share. Each row has
two numbers: all time, and the last 12 months (by the record's own date where it has one, otherwise when it was added).

Pure data, no HTML; the command is core/management/commands/usage_counts.py.
"""
from datetime import timedelta

from django.db.models import Count
from django.utils import timezone

from .models import (ChangeOrder, CreditMemo, Estimate, InsuranceClaim, Invoice, Job, MaterialOrder, Payment, QbdOrderPush, QbdPaymentPush, QbdPush,
                     QbdSubOrderPush, StripePayout, SubWorkOrder)

YEAR_DAYS = 365


def _since(now=None):
    return (now or timezone.now()) - timedelta(days=YEAR_DAYS)


def _row(label, qs, recent_filter):
    return (label, qs.count(), qs.filter(**recent_filter).count())


def _by_choice(qs, field, choices, recent_filter, prefix=""):
    """One row per choice (in the model's own order), counting all time and recent in two grouped queries; choices with none are left out."""
    total = dict(qs.values_list(field).annotate(n=Count("pk")))
    recent = dict(qs.filter(**recent_filter).values_list(field).annotate(n=Count("pk")))
    labels = dict(choices)
    rows = [(f"{prefix}{labels[value]}", total[value], recent.get(value, 0)) for value in labels if total.get(value)]
    rows += [(f"{prefix}{value or '(blank)'}", n, recent.get(value, 0)) for value, n in total.items() if value not in labels and n]   # values no longer in the list
    return rows


def build(now=None):
    """[(section title, [(label, all time, last 12 months), ...]), ...]"""
    since = _since(now)
    since_day = since.date()
    made = {"created_at__gte": since}
    sections = []

    jobs = Job.objects.all()
    sections.append(("Jobs", [_row("All jobs", jobs, made)] + _by_choice(jobs, "job_type", Job.JobType.choices, made, "  type: ")
                     + [_row("  with an insurance claim", jobs.filter(claim__isnull=False), made)]))

    inv = Invoice.objects.all()
    rows = [_row("All invoices", inv, made)]
    rows += _by_choice(inv, "kind", Invoice.Kind.choices, made, "  kind: ")
    rows += _by_choice(inv, "status", Invoice.Status.choices, made, "  status: ")
    rows += [_row("  with sales tax", inv.exclude(tax_rate=0), made),
             _row("  pay applications (progress billing)", inv.exclude(application_no=None), made),
             _row("  came from QuickBooks", inv.exclude(source_ref=""), made)]
    sections.append(("Invoices", rows))

    pay = Payment.objects.all()
    got = {"received_at__gte": since_day}
    rows = [_row("All payments", pay, got)]
    rows += _by_choice(pay, "method", Payment.Method.choices, got, "  method: ")
    rows += [_row("  refunds (money back out)", pay.filter(amount_cents__lt=0), got),
             _row("  with a card fee added on", pay.exclude(fee_cents=0), got),
             _row("  through Stripe", pay.filter(provider="stripe"), got),
             _row("  came from QuickBooks", pay.filter(provider="quickbooks"), got)]
    sections.append(("Payments", rows))

    cm = CreditMemo.objects.all()
    sections.append(("Credit memos", [_row("All credit memos", cm, {"issued_on__gte": since_day})]
                     + _by_choice(cm, "status", CreditMemo.Status.choices, {"issued_on__gte": since_day}, "  status: ")))

    est = Estimate.objects.all()
    sections.append(("Estimates and change orders", [_row("Estimates", est, made)] + _by_choice(est, "status", Estimate.Status.choices, made, "  status: ")
                     + [_row("Change orders", ChangeOrder.objects.all(), made)]
                     + _by_choice(ChangeOrder.objects.all(), "status", ChangeOrder.Status.choices, made, "  status: ")))

    mo = MaterialOrder.objects.all()
    swo = SubWorkOrder.objects.all()
    sections.append(("Purchase orders", [_row("Material orders", mo, made)] + _by_choice(mo, "status", MaterialOrder.Status.choices, made, "  status: ")
                     + [_row("Subcontractor work orders", swo, made)] + _by_choice(swo, "status", SubWorkOrder.Status.choices, made, "  status: ")))

    claims = InsuranceClaim.objects.all()
    sections.append(("Insurance claims", [_row("All claims", claims, made)] + _by_choice(claims, "status", InsuranceClaim.Status.choices, made, "  status: ")))

    sent = {"created_at__gte": since}
    outcomes = QbdPush.Outcome.choices
    rows = []
    for label, model in (("Invoices", QbdPush), ("Payments", QbdPaymentPush), ("Material orders", QbdOrderPush), ("Subcontractor work orders", QbdSubOrderPush)):
        qs = model.objects.all()
        rows += [_row(label, qs, sent)] + _by_choice(qs, "outcome", outcomes, sent, "  ")
    payouts = StripePayout.objects.exclude(outcome="")
    rows += [_row("Stripe payouts", payouts, {"arrived_on__gte": since_day})] + _by_choice(payouts, "outcome", outcomes, {"arrived_on__gte": since_day}, "  ")
    sections.append(("Sent to QuickBooks Desktop", rows))
    return sections


def as_text(sections, now=None):
    now = timezone.localtime(now or timezone.now())
    width = max(len(label) for _, rows in sections for label, _, _ in rows)
    lines = [f"Topside usage counts, {now:%Y-%m-%d %H:%M}. Totals only: no names, addresses or amounts.",
             f"{'':{width}}  {'all time':>9}  {'last 12 mo':>10}"]
    for title, rows in sections:
        lines += ["", title]
        lines += [f"{label:{width}}  {total:>9,}  {recent:>10,}" for label, total, recent in rows]
    return "\n".join(lines) + "\n"
