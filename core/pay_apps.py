"""
Progress billing for larger jobs: an application for payment, laid out the way AIA's G702 / G703 are (a summary page and a continuation
sheet measured against a schedule of values), with retainage held back until released.

How the pieces fit:
- The job's *schedule of values* (SovLine) lists the work items and what each is worth. It starts from the accepted estimate, scaled to
  the contract total, and the original items are locked once an application exists. Work added later is a *change order* item.
- Each *application* is an ordinary Invoice (kind Progress) with ONE line: the amount due this time. So its balance, payments, customer
  link, email and QuickBooks invoice all work as they do for any invoice. The detail (the G702 / G703 figures) is saved with it in
  `Invoice.app_data` as it was when the application was made, and `PayAppLine` rows hold what was claimed on each item.
- Retainage is a percent of everything completed and stored to date. This application is billed for (completed - retainage) minus what
  earlier applications already billed. "Release retainage" bills the held-back total as well (normally the last one).
- Columns follow G703: C scheduled value, D previous work, E work this period, F materials presently stored, G total completed and stored
  (D+E+F), % complete, H balance to finish. Nothing here is AIA's own form; see the README note.

Pure data layer (no HTML) so it can be unit-tested; core/pay_app_views.py holds the pages.
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .models import Estimate, Invoice, InvoiceLine, Job, PayAppLine, SovLine

MAX_ITEMS = 80


class PayAppError(Exception):
    """Something the office can fix; the message is shown on the form."""


# --------------------------------------------------------------------------
# Reading the state of a job
# --------------------------------------------------------------------------
def applications(job, exclude=None):
    """Non-void applications, oldest first. `exclude` leaves out one (the draft being edited)."""
    qs = job.invoices.exclude(status=Invoice.Status.VOID).exclude(application_no=None)
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    return list(qs.order_by("application_no", "pk"))


def is_set_up(job):
    return job.sov_lines.exists()


def is_billed(job):
    return bool(applications(job))


def draft_application(job):
    return next((i for i in applications(job) if i.status == Invoice.Status.DRAFT), None)


def next_number(job):
    return max([i.application_no for i in applications(job)], default=0) + 1


def accepted_estimate(job):
    return job.estimates.filter(status=Estimate.Status.ACCEPTED).prefetch_related("lines").order_by("-accepted_at", "-version", "-pk").first()


def suggest_items(job):
    """Starting schedule of values: the accepted estimate's lines scaled to the contract total (which includes tax), else one item."""
    from . import change_orders
    contract = change_orders.original_contract(job)          # approved change orders get their own lines (sync_sov), so they are not scaled into the originals
    est = accepted_estimate(job)
    raw = [(ln.description, ln.total_cents) for ln in est.lines.all() if ln.total_cents > 0] if est else []
    base = sum(c for _, c in raw)
    if not raw or not base or not contract:
        return [{"description": "Contract work", "scheduled_cents": contract}]
    out = [{"description": d, "scheduled_cents": c * contract // base} for d, c in raw]
    out[-1]["scheduled_cents"] += contract - sum(o["scheduled_cents"] for o in out)       # the last item absorbs rounding
    return out


def _money(text, label):
    try:
        value = Decimal((text or "").replace("$", "").replace(",", "").strip() or "0")
    except InvalidOperation:
        raise PayAppError(f"\"{text}\" is not an amount ({label}).")
    if value < 0 or value > Decimal("100000000"):
        raise PayAppError(f"The amount {text} ({label}) is out of range.")
    return int((value * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def parse_pct(text, label="Retainage"):
    try:
        pct = Decimal((text or "").replace("%", "").strip() or "0")
    except InvalidOperation:
        raise PayAppError(f"{label}: \"{text}\" is not a percent.")
    if pct < 0 or pct > 25:
        raise PayAppError(f"{label} must be between 0 and 25 percent.")
    return pct.quantize(Decimal("0.1"))


def parse_items(descs, amounts, what="item"):
    out = []
    for n, (d, a) in enumerate(zip(descs, amounts), 1):
        d, a = (d or "").strip(), (a or "").strip()
        if not d and not a:
            continue
        if not d:
            raise PayAppError(f"Row {n} has an amount but no description.")
        cents = _money(a, f"row {n}")
        if cents <= 0:
            raise PayAppError(f"\"{d}\" needs an amount more than $0.00.")
        out.append({"description": d[:300], "scheduled_cents": cents})
    if len(out) > MAX_ITEMS:
        raise PayAppError(f"At most {MAX_ITEMS} items.")
    return out


# --------------------------------------------------------------------------
# Setting up the schedule of values
# --------------------------------------------------------------------------
@transaction.atomic
def save_setup(job, retainage_pct, original=None, change_orders=()):
    """
    Save retainage, the original items (only while nothing is billed; pass None to leave them) and any new change-order items.
    """
    if original is not None:
        if is_billed(job):
            raise PayAppError("The original items cannot change once an application exists. Add a change order instead, or void the applications.")
        if not original:
            raise PayAppError("Add at least one work item.")
        PayAppLine.objects.filter(invoice__job=job, invoice__status=Invoice.Status.VOID).delete()     # voided applications keep their saved figures
        job.sov_lines.filter(change_order=False).delete()
        for n, it in enumerate(original):
            SovLine.objects.create(job=job, description=it["description"], scheduled_cents=it["scheduled_cents"], sort_order=n)
    if not job.sov_lines.exists():
        raise PayAppError("Add at least one work item.")
    n0 = job.sov_lines.filter(change_order=True).count()
    for n, it in enumerate(change_orders, n0):
        SovLine.objects.create(job=job, description=it["description"], scheduled_cents=it["scheduled_cents"], change_order=True, sort_order=n)
    job.retainage_pct = retainage_pct
    job.save(update_fields=["retainage_pct", "updated_at"])
    from . import change_orders as co_rules
    co_rules.sync_sov(job)                  # change orders approved before billing was set up get their lines now


# --------------------------------------------------------------------------
# Making an application
# --------------------------------------------------------------------------
def _previous_work(job, exclude=None):
    prev = {}
    qs = PayAppLine.objects.filter(invoice__job=job).exclude(invoice__status=Invoice.Status.VOID)
    if exclude is not None:
        qs = qs.exclude(invoice=exclude)
    for pl in qs:
        prev[pl.sov_line_id] = prev.get(pl.sov_line_id, 0) + pl.work_cents
    return prev


def _last_stored(job, exclude=None):
    """Materials presently stored as of the latest application (the figure carries forward as the starting point)."""
    apps = applications(job, exclude)
    if not apps:
        return {}
    return {pl.sov_line_id: pl.stored_cents for pl in PayAppLine.objects.filter(invoice=apps[-1])}


def starting_rows(job, exclude=None):
    """What the form shows before anything is typed: each item with its previous work and currently stored materials."""
    prev, stored = _previous_work(job, exclude), _last_stored(job, exclude)
    rows = []
    for it in job.sov_lines.all():
        d = prev.get(it.pk, 0)
        rows.append({"id": it.pk, "description": it.description, "scheduled": it.scheduled_cents, "previous": d, "stored": stored.get(it.pk, 0),
                     "change_order": it.change_order, "pct_previous": _pct(d + stored.get(it.pk, 0), it.scheduled_cents)})
    return rows


def _pct(part, whole):
    return str((Decimal(part) * 100 / Decimal(whole)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)) if whole else "0.0"


def _retention(completed, pct):
    return int((Decimal(completed) * pct / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def calculate(job, claims, release=False, period_to=None, exclude=None):
    """
    claims: {sov_line_id: (work_this_period_cents, stored_now_cents)}. Returns the saved-figures dict (see Invoice.app_data) and raises
    PayAppError when something is over-claimed or there is nothing new to bill.
    """
    items = list(job.sov_lines.all())
    if not items:
        raise PayAppError("Set up the schedule of values first.")
    prev = _previous_work(job, exclude)
    pct = Decimal(job.retainage_pct)
    lines, total_c, total_g = [], 0, 0
    for it in items:
        work, stored = claims.get(it.pk, (0, 0))
        d = prev.get(it.pk, 0)
        g = d + work + stored
        if g > it.scheduled_cents:
            raise PayAppError(f"\"{it.description}\": work completed and stored materials would be ${g / 100:,.2f}, more than its scheduled value of ${it.scheduled_cents / 100:,.2f}.")
        lines.append({"sov": it.pk, "description": it.description, "change_order": it.change_order, "scheduled": it.scheduled_cents, "previous": d, "work": work,
                      "stored": stored, "total": g, "pct": _pct(g, it.scheduled_cents), "balance": it.scheduled_cents - g})
        total_c += it.scheduled_cents
        total_g += g
    original = sum(it.scheduled_cents for it in items if not it.change_order)
    previous_certs = sum(i.subtotal_cents for i in applications(job, exclude))
    held = 0 if release else _retention(total_g, pct)
    earned = total_g - held
    due = earned - previous_certs
    if due <= 0:
        raise PayAppError("There is nothing new to bill: this comes to $0.00 more than earlier applications. Enter work done this period" + (", or release the retainage." if previous_certs else "."))
    return {"no": exclude.application_no if exclude is not None else next_number(job), "period_to": (period_to or timezone.localdate()).isoformat(), "retainage_pct": str(pct), "released": bool(release),
            "g702": {"original": original, "changes": total_c - original, "contract_to_date": total_c, "completed": total_g, "retainage": held, "earned": earned,
                     "previous": previous_certs, "due": due, "balance_to_finish": total_c - earned},
            "lines": lines}


def parse_claims(job, post):
    """Dollar boxes work_<id> and stored_<id> from the form."""
    claims = {}
    for it in job.sov_lines.all():
        claims[it.pk] = (_money(post.get(f"work_{it.pk}", ""), f"{it.description}, work this period"), _money(post.get(f"stored_{it.pk}", ""), f"{it.description}, stored materials"))
    return claims


def description(data):
    from datetime import date
    d = date.fromisoformat(data["period_to"])
    tail = " (retainage released)" if data["released"] else (f" (less {Decimal(data['retainage_pct']).normalize():f}% retainage)" if data["g702"]["retainage"] else "")
    return f"Application for Payment No. {data['no']}, work completed through {d:%B} {d.day}, {d.year}{tail}"[:300]


def _hold_job(job):
    """Holds the job's row until the transaction ends, so only one application is made for it at a time (r368)."""
    Job.objects.select_for_update().filter(pk=job.pk).first()


@transaction.atomic
def create(job, claims, release=False, period_to=None, due=None):
    # r368: two people making an application on the same job at the same moment both found no draft and both took the same number.
    # Holding the job first means the second one waits, then sees the first one's draft and is told to send or void it.
    _hold_job(job)
    if draft_application(job):
        raise PayAppError("There is already a draft application for this job. Send or void it first.")
    data = calculate(job, claims, release, period_to)
    inv = Invoice.objects.create(job=job, kind=Invoice.Kind.PROGRESS, status=Invoice.Status.DRAFT, due_date=due, tax_rate=0,
                                 application_no=data["no"], period_to=period_to or timezone.localdate(), app_data=data)
    InvoiceLine.objects.create(invoice=inv, description=description(data), quantity=1, unit_price_cents=data["g702"]["due"])
    for ln in data["lines"]:
        if ln["work"] or ln["stored"]:
            PayAppLine.objects.create(invoice=inv, sov_line_id=ln["sov"], work_cents=ln["work"], stored_cents=ln["stored"])
    return inv


def can_edit(invoice):
    """Only a draft application can be changed; once it is sent, void it and make a new one."""
    return bool(invoice.application_no) and invoice.status == Invoice.Status.DRAFT


def current_claims(invoice):
    """{sov_line_id: (work, stored)} as saved on an application."""
    return {pl.sov_line_id: (pl.work_cents, pl.stored_cents) for pl in invoice.app_lines.all()}


@transaction.atomic
def update(invoice, claims, release=False, period_to=None, due=None):
    """Change a draft application in place: same number, same invoice, new figures."""
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if not can_edit(invoice):
        raise PayAppError("Only a draft application can be changed. This one has been sent; void it and make a new one.")
    data = calculate(invoice.job, claims, release, period_to, exclude=invoice)
    invoice.app_data, invoice.period_to, invoice.due_date = data, period_to or invoice.period_to, due
    invoice.save(update_fields=["app_data", "period_to", "due_date", "updated_at"])
    line = invoice.lines.order_by("pk").first()
    line.description, line.quantity, line.unit_price_cents = description(data), 1, data["g702"]["due"]
    line.save()
    invoice.lines.exclude(pk=line.pk).delete()
    invoice.app_lines.all().delete()
    for ln in data["lines"]:
        if ln["work"] or ln["stored"]:
            PayAppLine.objects.create(invoice=invoice, sov_line_id=ln["sov"], work_cents=ln["work"], stored_cents=ln["stored"])
    return invoice


def display(invoice):
    """The saved figures with dollar text, for the printed pages. None when the invoice is not an application."""
    data = invoice.app_data
    if not data:
        return None
    m = lambda c: f"{c / 100:,.2f}"
    g = data["g702"]
    from datetime import date
    d = date.fromisoformat(data["period_to"])
    return {
        "no": data["no"], "period_to": f"{d:%B} {d.day}, {d.year}", "retainage_pct": f"{Decimal(data['retainage_pct']).normalize():f}", "released": data["released"],
        "g702": {k: m(v) for k, v in g.items()},
        "lines": [{**ln, **{k: m(ln[k]) for k in ("scheduled", "previous", "work", "stored", "total", "balance")}} for ln in data["lines"]],
        "totals": {k: m(sum(ln[k] for ln in data["lines"])) for k in ("scheduled", "previous", "work", "stored", "total", "balance")},
        "total_pct": _pct(g["completed"], g["contract_to_date"]),
    }
