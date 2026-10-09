"""
Insurance claim tracker: what each insurance company owes us, and which claims need a nudge.

For every claim we work out
  * RCV  - the replacement cost: the final RCV if there is one, otherwise the latest initial RCV plus every supplement;
  * ACV  - the actual cash value from the latest initial ACV entry (blank when none was recorded);
  * the depreciation holdback - the latest "Depreciation holdback" entry, else RCV minus ACV;
  * what the insurer should pay in all (RCV minus the customer's deductible), what has come in as "Insurance check"
    payments on the job's invoices, and what is still to come.
A claim is "quiet" when nobody has talked to the insurer for QUIET_DAYS and no follow-up is booked for the future.

Pure data layer (no HTML) so it can be unit-tested; the page is in core/claim_views.py.
"""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import ClaimAmount, Communication, InsuranceClaim, Note, Payment

QUIET_DAYS = 14
MONEY_MAX_CENTS = 100_000_000_00      # $100 million; a typo guard
S = InsuranceClaim.Status
K = ClaimAmount.Kind

OPEN = (S.FILED, S.SCHEDULED, S.APPROVED, S.SUPPLEMENTING)
GROUPS = {
    "open": ("Open", OPEN),
    "denied": ("Denied", (S.DENIED,)),
    "closed": ("Closed", (S.CLOSED,)),
    "all": ("All", tuple(s for s, _ in S.choices)),
}


class ClaimError(Exception):
    """Something the person can fix; the message is shown to them."""


def today():
    return timezone.localdate()


def figures(claim, amounts, paid_cents):
    """The money picture for one claim. `amounts` is every ClaimAmount row for it (oldest first)."""
    by = {}
    for a in amounts:
        by.setdefault(a.kind, []).append(a)
    latest = lambda kind: by[kind][-1].amount_cents if by.get(kind) else None
    supplements = sum(a.amount_cents for a in by.get(K.SUPPLEMENT, []))
    final, initial = latest(K.FINAL_RCV), latest(K.INITIAL_RCV)
    if final is not None:
        rcv = final
    elif initial is not None:
        rcv = initial + supplements
    else:
        rcv = supplements if supplements else None
    acv = latest(K.INITIAL_ACV)
    holdback = latest(K.DEPRECIATION)
    if holdback is None and rcv is not None and acv is not None:
        holdback = max(rcv - acv, 0)
    deductible = claim.deductible_cents or 0
    expected = max(rcv - deductible, 0) if rcv is not None else None
    # A denied claim is not expected to pay anything.
    if claim.status == S.DENIED:
        expected = 0 if expected is not None else None
    to_come = max(expected - paid_cents, 0) if expected is not None else None
    return {"rcv": rcv, "acv": acv, "holdback": holdback, "deductible": deductible, "supplements": supplements,
            "expected": expected, "paid": paid_cents, "to_come": to_come}


def follow_up_state(claim, now=None):
    """'overdue' | 'today' | 'soon' | 'none' for an open claim's next follow-up date."""
    now = now or today()
    if claim.status == S.CLOSED or not claim.next_follow_up:
        return "none"
    if claim.next_follow_up < now:
        return "overdue"
    return "today" if claim.next_follow_up == now else "soon"


def last_activity(claim):
    days = [d for d in (claim.last_contact_on, claim.filed_on) if d]
    return max(days) if days else timezone.localtime(claim.created_at).date()


def is_quiet(claim, now=None):
    now = now or today()
    if claim.status not in OPEN:
        return False
    if claim.next_follow_up and claim.next_follow_up >= now:
        return False
    return (now - last_activity(claim)).days >= QUIET_DAYS


def money_text(cents):
    return "—" if cents is None else f"${cents / 100:,.2f}"


def build(group="open", carrier="", search="", now=None):
    """Everything the Claims page shows: rows (most urgent first), tiles, and the carriers for the filter."""
    now = now or today()
    group = group if group in GROUPS else "open"
    base = InsuranceClaim.objects.select_related("job", "job__primary_contact", "job__site")
    carriers = sorted({c for c in base.values_list("carrier", flat=True) if c}, key=str.lower)
    qs = base.filter(status__in=GROUPS[group][1])
    if carrier:
        qs = qs.filter(carrier__iexact=carrier)
    claims = list(qs)
    term = (search or "").strip().lower()
    if term:
        def hit(c):
            hay = " ".join([c.carrier, c.claim_number, c.policy_number, c.adjuster_name, c.job.job_number or "",
                            c.job.primary_contact.name, c.job.site.address, c.job.site.city])
            return term in hay.lower()
        claims = [c for c in claims if hit(c)]
    ids = [c.pk for c in claims]
    amounts, paid = {}, {}
    for a in ClaimAmount.objects.filter(claim_id__in=ids).order_by("recorded_at", "id"):
        amounts.setdefault(a.claim_id, []).append(a)
    job_ids = [c.job_id for c in claims]
    for row in (Payment.objects.filter(invoice__job_id__in=job_ids, method=Payment.Method.INSURANCE_CHECK)
                .values("invoice__job_id").annotate(t=Sum("amount_cents"))):
        paid[row["invoice__job_id"]] = row["t"] or 0

    rows = []
    for c in claims:
        fig = figures(c, amounts.get(c.pk, []), paid.get(c.job_id, 0))
        state = follow_up_state(c, now)
        quiet = is_quiet(c, now)
        days_open = (now - c.filed_on).days if c.filed_on else None
        rows.append({
            "claim": c, "job": c.job, "fig": fig, "follow": state, "quiet": quiet, "days_open": days_open,
            "since_contact": (now - c.last_contact_on).days if c.last_contact_on else None,
            "history": amounts.get(c.pk, []),
            "denied": c.status == S.DENIED, "closed": c.status == S.CLOSED,
        })
    def urgency(r):
        if r["closed"]:
            return 6
        if r["follow"] == "overdue":
            return 0
        if r["follow"] == "today" or r["denied"]:
            return 1
        return 2 if r["quiet"] else (3 if r["follow"] == "soon" else 4)
    rows.sort(key=lambda r: (urgency(r), r["claim"].next_follow_up or date.max, -(r["days_open"] or 0)))

    open_rows = [r for r in rows if r["claim"].status in OPEN]
    tiles = {
        "open": len(open_rows),
        "to_come": sum(r["fig"]["to_come"] or 0 for r in open_rows),
        "holdback": sum(r["fig"]["holdback"] or 0 for r in open_rows),
        "due": sum(1 for r in open_rows if r["follow"] in ("overdue", "today")),
        "quiet": sum(1 for r in open_rows if r["quiet"]),
        "missing": sum(1 for r in open_rows if r["fig"]["rcv"] is None),
    }
    counts = {key: InsuranceClaim.objects.filter(status__in=st).count() for key, (_, st) in GROUPS.items()}
    return {"rows": rows, "tiles": tiles, "carriers": carriers, "group": group, "groups": GROUPS, "counts": counts,
            "carrier": carrier, "search": search or "", "today": now}


def attention_counts(now=None):
    """(follow-ups due or overdue, quiet claims) across all open claims; used by the dashboard."""
    now = now or today()
    claims = list(InsuranceClaim.objects.filter(status__in=OPEN))
    due = sum(1 for c in claims if follow_up_state(c, now) in ("overdue", "today"))
    quiet = sum(1 for c in claims if is_quiet(c, now))
    return due, quiet


# --------------------------------------------------------------------------
# Actions from the Claims page
# --------------------------------------------------------------------------
def _claim(claim_id):
    claim = InsuranceClaim.objects.select_related("job", "job__primary_contact").filter(pk=claim_id).first()
    if claim is None:
        raise ClaimError("That claim no longer exists. Refresh the page.")
    return claim


def _date(value, what, allow_blank=True):
    if value in (None, ""):
        if allow_blank:
            return None
        raise ClaimError(f"Pick {what}.")
    if not isinstance(value, str):
        raise ClaimError(f"That {what} isn't a date.")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ClaimError(f"That {what} isn't a date.")


def _clean_note(value, limit=300):
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        raise ClaimError(f"Keep that under {limit} letters.")
    return text


def set_status(claim_id, status):
    claim = _claim(claim_id)
    if status not in dict(S.choices):
        raise ClaimError("That isn't a claim status.")
    claim.status = status
    fields = ["status", "updated_at"]
    if status == S.CLOSED and claim.next_follow_up:
        claim.next_follow_up, claim.follow_up_note = None, ""
        fields += ["next_follow_up", "follow_up_note"]
    claim.save(update_fields=fields)
    return claim


def set_follow_up(claim_id, when, note=""):
    claim = _claim(claim_id)
    claim.next_follow_up = _date(when, "follow-up day")
    claim.follow_up_note = _clean_note(note) if claim.next_follow_up else ""
    claim.save(update_fields=["next_follow_up", "follow_up_note", "updated_at"])
    return claim


def log_contact(claim_id, user, what, next_when=None, next_note="", now=None):
    """Record a talk with the insurance company: updates 'last contact', adds a job note, and may book the next follow-up."""
    claim = _claim(claim_id)
    what = _clean_note(what, 500)
    if not what:
        raise ClaimError("Write what was said, so the next person knows.")
    nxt = _date(next_when, "follow-up day")
    now = now or today()
    with transaction.atomic():
        claim.last_contact_on = now
        claim.next_follow_up = nxt
        claim.follow_up_note = _clean_note(next_note) if nxt else ""
        claim.save(update_fields=["last_contact_on", "next_follow_up", "follow_up_note", "updated_at"])
        Note.objects.create(job=claim.job, author=user if getattr(user, "pk", None) else None,
                            body=f"Insurance ({claim.carrier}): {what}")
    return claim


def add_amount(claim_id, kind, dollars, note="", when=None):
    claim = _claim(claim_id)
    if kind not in dict(K.choices):
        raise ClaimError("That isn't a kind of amount.")
    if isinstance(dollars, bool):
        raise ClaimError("Type the amount in dollars.")
    try:
        value = Decimal(str(dollars).replace("$", "").replace(",", "").strip())
    except (InvalidOperation, ValueError):
        raise ClaimError("Type the amount in dollars, like 12500 or 12,500.50.")
    if not value.is_finite() or value <= 0:
        raise ClaimError("The amount has to be more than zero.")
    cents = int((value * 100).quantize(Decimal(1)))
    if cents > MONEY_MAX_CENTS:
        raise ClaimError("That amount looks too big. Check the zeros.")
    row = ClaimAmount.objects.create(claim=claim, kind=kind, amount_cents=cents, recorded_at=_date(when, "day") or today(),
                                     note=_clean_note(note))
    return claim, row
