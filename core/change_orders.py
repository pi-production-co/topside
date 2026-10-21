"""
Change orders: extra or changed work priced after the contract is signed.

Life of one:  draft -> sent (customer link live) -> approved or declined.  Office staff can also record an approval on paper, by phone or by email.
Approving does three things, once:
  * raises the job's contract total by the change order's total (price lines + tax)
  * when progress billing is set up, adds a "Change order N" line to the schedule of values so the next pay application can bill it
    (if it is set up later, `sync_sov` adds the lines then)
  * if it adds working days to a timeline phase, lengthens that phase and moves the phases that follow it (core/phases.py)
An approved change order is never edited. Void is only for ones that were never approved.

Pure data layer (no HTML) so it can be unit-tested; core/change_order_views.py holds the pages.
"""
import logging
import secrets
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from . import estimate_share, phases
from .models import ChangeOrder, ChangeOrderLine, Job, Note, SovLine

log = logging.getLogger(__name__)
MAX_LINES = 40
MAX_DAYS = 120
NAME_MAX = 120


class ChangeOrderError(Exception):
    """Something staff or the customer can fix; the message is shown as-is."""


S = ChangeOrder.Status


# ---- who ----------------------------------------------------------------------------------
def may_view(user):
    return bool(user.has_perm("core.view_changeorder") or user.has_perm("core.change_changeorder"))


def may_edit(user):
    return bool(user.has_perm("core.change_changeorder") and user.has_perm("core.add_changeorder"))


# ---- reading --------------------------------------------------------------------------------
def for_job(job):
    return list(job.change_orders.prefetch_related("lines").order_by("number"))


def approved_total(job):
    """Cents added to the contract by approved change orders."""
    return sum(c.approved_total_cents or 0 for c in job.change_orders.filter(status=S.APPROVED, applied=True))


def original_contract(job):
    """The contract total before change orders (what the accepted estimate set)."""
    return max((job.contract_total_cents or 0) - approved_total(job), 0)


def pending(qs=None):
    return (qs if qs is not None else ChangeOrder.objects.all()).filter(status__in=(S.DRAFT, S.SENT))


def editable(co):
    return co.status == S.DRAFT


def money(cents):
    return f"${cents / 100:,.2f}"


# ---- making and editing -----------------------------------------------------------------------
def _clean(text, limit):
    return "\n".join(line.rstrip() for line in str(text or "").replace("\r", "").strip().split("\n"))[:limit]


def default_tax_rate(job):
    est = job.estimates.filter(status="accepted").order_by("-accepted_at", "-pk").first()
    return est.tax_rate if est else Decimal(0)


@transaction.atomic
def create(job, title, user=None, reason=""):
    title = " ".join(str(title or "").split())[:200]
    if not title:
        raise ChangeOrderError("Give the change order a short title, like \"Replace rotted decking\".")
    job = Job.objects.select_for_update().get(pk=job.pk)
    n = (job.change_orders.order_by("-number").values_list("number", flat=True).first() or 0) + 1
    return ChangeOrder.objects.create(job=job, number=n, title=title, reason=_clean(reason, 4000), tax_rate=default_tax_rate(job),
                                      created_by=user if getattr(user, "pk", None) else None)


def _money(text, label):
    try:
        v = Decimal(str(text or "").replace("$", "").replace(",", "").strip() or "0")
    except InvalidOperation:
        raise ChangeOrderError(f"\"{text}\" is not an amount ({label}).")
    if v < 0 or v > Decimal("100000000"):
        raise ChangeOrderError(f"The amount {text} ({label}) is out of range.")
    return int((v * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def parse_lines(descs, qtys, prices):
    out = []
    for n, (d, q, p) in enumerate(zip(descs, qtys, prices), 1):
        d, q, p = (d or "").strip(), (q or "").strip(), (p or "").strip()
        if not d and not p:
            continue
        if not d:
            raise ChangeOrderError(f"Row {n} has a price but no description.")
        try:
            qty = Decimal(q or "1")
        except InvalidOperation:
            raise ChangeOrderError(f"\"{q}\" is not a quantity (row {n}).")
        if qty <= 0 or qty > 1000000:
            raise ChangeOrderError(f"The quantity on row {n} must be more than 0.")
        cents = _money(p, f"row {n}")
        if cents <= 0:
            raise ChangeOrderError(f"\"{d}\" needs a price more than $0.00.")
        out.append({"description": d[:300], "quantity": qty.quantize(Decimal("0.01")), "unit_price_cents": cents})
    if len(out) > MAX_LINES:
        raise ChangeOrderError(f"At most {MAX_LINES} lines.")
    return out


@transaction.atomic
def save(co, title, reason, tax_pct, days, phase_id, lines):
    """Save details and lines of a draft. `tax_pct` is a percent like "8.25"."""
    co = ChangeOrder.objects.select_for_update().get(pk=co.pk)
    if not editable(co):
        raise ChangeOrderError("Only a draft can be edited. Use \"Back to draft\" first if the customer hasn't approved it.")
    title = " ".join(str(title or "").split())[:200]
    if not title:
        raise ChangeOrderError("The title can't be empty.")
    try:
        pct = Decimal(str(tax_pct or "0").replace("%", "").strip() or "0")
    except InvalidOperation:
        raise ChangeOrderError("The tax percent isn't a number.")
    if pct < 0 or pct > 25:
        raise ChangeOrderError("Tax must be between 0 and 25 percent.")
    try:
        days = int(str(days or "0").strip() or "0")
    except ValueError:
        raise ChangeOrderError("Working days must be a whole number.")
    if days < 0 or days > MAX_DAYS:
        raise ChangeOrderError(f"Working days must be 0 to {MAX_DAYS}.")
    phase = None
    if phase_id:
        phase = co.job.phases.filter(pk=phase_id).first()
        if phase is None:
            raise ChangeOrderError("That phase isn't on this job's timeline.")
    if days and phase is None and co.job.phases.exists():
        raise ChangeOrderError("Pick which timeline phase gets longer, or set the working days to 0.")
    co.title, co.reason, co.days_added, co.phase = title, _clean(reason, 4000), days, phase
    co.tax_rate = (pct / 100).quantize(Decimal("0.0001"))
    co.save()
    co.lines.all().delete()
    for n, ln in enumerate(lines):
        ChangeOrderLine.objects.create(change_order=co, sort_order=n, **ln)
    return co


# ---- the customer's link -------------------------------------------------------------------------
def ensure_token(co):
    if not co.share_token:
        co.share_token = secrets.token_urlsafe(32)
        co.save(update_fields=["share_token", "updated_at"])
    return co.share_token


def new_token(co):
    co.share_token = secrets.token_urlsafe(32)
    co.save(update_fields=["share_token", "updated_at"])
    return co.share_token


def find(token):
    if not token or len(token) > 64:
        return None
    return ChangeOrder.objects.select_related("job__primary_contact", "job__site").filter(share_token=token).exclude(status__in=(S.DRAFT, S.VOID)).first()


def make_live(co):
    """Turn the customer link on: the change order is now waiting for approval."""
    with transaction.atomic():
        co = ChangeOrder.objects.select_for_update().get(pk=co.pk)
        if co.status in (S.SENT,):
            return co
        if co.status != S.DRAFT:
            raise ChangeOrderError("Only a draft can be sent for approval.")
        if not co.lines.exists() or co.total_cents <= 0:
            raise ChangeOrderError("Add at least one priced line before sending it.")
        ensure_token(co)
        co.status, co.sent_at = S.SENT, timezone.now()
        co.save(update_fields=["status", "sent_at", "updated_at"])
    return co


def reopen(co):
    """Back to draft (from waiting or declined), so it can be edited. The old link stops working until it is sent again."""
    with transaction.atomic():
        co = ChangeOrder.objects.select_for_update().get(pk=co.pk)
        if co.status not in (S.SENT, S.DECLINED):
            raise ChangeOrderError("Only a change order that is waiting or declined can go back to draft.")
        co.status, co.decided_at, co.decline_reason, co.decided_how, co.decided_name = S.DRAFT, None, "", "", ""
        co.save(update_fields=["status", "decided_at", "decline_reason", "decided_how", "decided_name", "updated_at"])
    return co


def void(co):
    with transaction.atomic():
        co = ChangeOrder.objects.select_for_update().get(pk=co.pk)
        if co.status == S.APPROVED:
            raise ChangeOrderError("An approved change order can't be voided. Make another change order that credits it, or fix the contract by hand.")
        co.status = S.VOID
        co.save(update_fields=["status", "updated_at"])
    return co


# ---- approving --------------------------------------------------------------------------------------
def _sov_text(co):
    return f"Change order {co.number}: {co.title}"[:300]


def sync_sov(job):
    """Give every approved change order a schedule-of-values line (when progress billing is set up). Safe to run again."""
    from . import pay_apps
    if not pay_apps.is_set_up(job):
        return 0
    made = 0
    for co in job.change_orders.filter(status=S.APPROVED, applied=True, sov_line__isnull=True):
        n = job.sov_lines.filter(change_order=True).count()
        co.sov_line = SovLine.objects.create(job=job, description=_sov_text(co), scheduled_cents=co.approved_total_cents or 0, change_order=True, sort_order=n)
        co.save(update_fields=["sov_line", "updated_at"])
        made += 1
    return made


def _lengthen(co):
    """Add the working days to the phase and move what follows. Returns a sentence for the note, or ''."""
    if not co.days_added:
        return ""
    p = co.phase
    if p is None:
        return f"Adds {co.days_added} working day{'s' if co.days_added != 1 else ''} to the schedule (no timeline phase was picked, so no dates were changed)."
    old = p.end_on
    p.end_on = phases.add_workdays(p.end_on, co.days_added)
    tag = f" CO{co.number}: +{co.days_added}d"
    p.notes = (p.notes + tag)[:300] if len(p.notes) + len(tag) <= 300 else p.notes
    p.save(update_fields=["end_on", "notes", "updated_at"])
    phases.reflow(p.job)
    return f"\"{p.name}\" now ends {p.end_on:%b} {p.end_on.day} instead of {old:%b} {old.day} (+{co.days_added} working day{'s' if co.days_added != 1 else ''})."


def approve(co, how, name="", ip=None, user=None, agreed=True):
    """Record approval and apply it. `how` is a ChangeOrder.How value. Returns the change order."""
    if how not in dict(ChangeOrder.How.choices):
        raise ChangeOrderError("Choose how the customer approved it.")
    name = " ".join(str(name or "").split())[:NAME_MAX]
    if how == ChangeOrder.How.ONLINE and (not name or not agreed):
        raise ChangeOrderError("Please type your full name and tick the box to approve.")
    with transaction.atomic():
        co = ChangeOrder.objects.select_for_update().select_related("job").get(pk=co.pk)
        if co.status == S.APPROVED:
            raise ChangeOrderError("This change order was already approved.")
        if co.status in (S.VOID, S.DECLINED) and how == ChangeOrder.How.ONLINE:
            raise ChangeOrderError("This change order can't be approved any more. Please call us.")
        if co.status == S.VOID:
            raise ChangeOrderError("A voided change order can't be approved.")
        if not co.lines.exists() or co.total_cents <= 0:
            raise ChangeOrderError("This change order has no priced lines.")
        total = co.total_cents
        job = Job.objects.select_for_update().get(pk=co.job_id)
        job.contract_total_cents = (job.contract_total_cents or 0) + total
        job.save(update_fields=["contract_total_cents", "updated_at"])
        co.status, co.decided_at, co.decided_how, co.decided_name, co.decided_ip = S.APPROVED, timezone.now(), how, name, ip
        co.approved_total_cents, co.applied, co.decline_reason = total, True, ""
        ensure_token(co)
        co.save()
        sov = sync_sov(job)
        sched = _lengthen(co)
        who = (user.get_full_name() or user.get_username()) if getattr(user, "pk", None) else (name or "The customer")
        body = f"{dict(ChangeOrder.How.choices)[how]}: change order {co.number}, {co.title} ({money(total)}). Contract total is now {money(job.contract_total_cents)}."
        if how != ChangeOrder.How.ONLINE:
            body = f"{who} recorded: {body}" + (f" Signed as \"{name}\"." if name else "")
        else:
            body = f"{body} Signed online as \"{name}\"."
        if sov:
            body += " Added to the progress-billing schedule of values."
        if sched:
            body += " " + sched
        Note.objects.create(job=job, author=user if getattr(user, "pk", None) else None, body=body)
    return co


def decline(co, reason="", ip=None):
    with transaction.atomic():
        co = ChangeOrder.objects.select_for_update().get(pk=co.pk)
        if co.status != S.SENT:
            raise ChangeOrderError("This change order isn't waiting for an answer.")
        co.status, co.decided_at, co.decided_ip = S.DECLINED, timezone.now(), ip
        co.decline_reason = _clean(reason, 500)
        co.save(update_fields=["status", "decided_at", "decided_ip", "decline_reason", "updated_at"])
        Note.objects.create(job=co.job, body=f"The customer declined change order {co.number}, {co.title} ({money(co.total_cents)})." + (f" Reason: {co.decline_reason}" if co.decline_reason else ""))
    return co


def notify(co, what):
    """Best-effort email to the office when the customer answers online."""
    estimate_share.notify_staff(f"Change order {co.number} {what}: {co.job.primary_contact.name}",
                                f"{co.job.primary_contact.name} {what} change order {co.number} ({co.title}, {money(co.total_cents)}) on {co.job.site}.")
