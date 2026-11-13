"""
Phase A of the growth milestone: leads in.

  request_estimate(...)     the public "Request an estimate" page: makes a Prospect (source "Website"), or adds to the open one with the same
                            phone or email, and records a text yes only when the person ticked the box (core/text_consent.py does that part)
  log_call(prospect, ...)   a call or message on a prospect: one line added to its notes, status and next follow-up date updated
  source_report(start, end) leads, sales and revenue per lead source, for the Lead sources page

Pure data layer (no HTML) so it can be unit-tested.
"""
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import Sum
from django.utils import timezone

from . import datefmt as _datefmt
from . import lead_alerts, sms, text_consent
from .models import Contact, Employee, Job, LeadLog, Payment, Prospect

SOURCE = "Website"
IP_LIMIT_PER_HOUR = 6
GLOBAL_LIMIT_PER_HOUR = 40          # all website requests together, in case a robot uses many connections
NEEDS = (("", "Not sure yet"), ("retail", "A new roof or replacement"), ("insurance", "Storm or insurance damage"), ("repair", "A repair or a leak"), ("commercial", "A commercial building"))
OUTCOMES = (
    ("reached", "Spoke with them"),
    ("appointment", "Spoke with them, visit or estimate set"),
    ("voicemail", "No answer, left a message"),
    ("no_answer", "No answer"),
    ("wrong_number", "Wrong or bad number"),
    ("not_interested", "Not interested"),
)


class LeadError(Exception):
    """Something the person can fix; the message is shown as-is."""


def _clean(text, limit):
    return " ".join(str(text or "").split())[:limit]


def _stamp(now=None):
    return _datefmt.md_clock(timezone.localtime(now or timezone.now()))


def _find_open(phone_number, email):
    for p in Prospect.objects.exclude(status__in=(Prospect.Status.NOT_A_FIT, Prospect.Status.CONVERTED)).order_by("-created_at")[:2000]:
        if email and p.email and p.email.lower() == email.lower():
            return p
        if phone_number and p.phone and sms.normalize(p.phone) == phone_number:
            return p
    return None


def request_estimate(name, phone, email, address, city, zip_code, need, message, consent, ip, company, sender="", now=None, answers=None):
    """The public form. Returns {'prospect': Prospect, 'repeat': bool, 'texts': bool, 'customer': bool}. Raises LeadError."""
    name, phone, email = _clean(name, 120), _clean(phone, 40), _clean(email, 254)
    address, city, zip_code = _clean(address, 200), _clean(city, 100), _clean(zip_code, 10)
    message, need = str(message or "").strip()[:2000], (need or "").strip()
    if not name:
        raise LeadError("Please enter your name.")
    if not phone and not email:
        raise LeadError("Please give us a phone number or an email address so we can reach you.")
    if email:
        try:
            validate_email(email)
        except ValidationError:
            raise LeadError("That email address doesn't look right.")
    number = sms.normalize(phone) if phone else ""
    if phone and not number:
        raise LeadError("That phone number doesn't look right. Check it, or leave it blank and give an email address.")
    if consent and not number:
        raise LeadError("To get texts, enter a mobile number we can text, like (501) 555-0123. Or leave the text box unticked.")
    if need not in dict(NEEDS):
        need = ""
    # The site has no shared cache, so the limit counts what was saved: requests tagged with this connection in the last hour.
    since = (now or timezone.now()) - timedelta(hours=1)
    tag = f"[from {ip}]" if ip else ""
    if (tag and Prospect.objects.filter(updated_at__gte=since, notes__contains=tag).count() >= IP_LIMIT_PER_HOUR) \
            or Prospect.objects.filter(source=SOURCE, created_at__gte=since).count() >= GLOBAL_LIMIT_PER_HOUR:
        raise LeadError("There have been a lot of requests just now. Please try again in an hour, or call the office.")
    texts = False
    if consent:
        text_consent.signup(name, phone, ip, company, now=now, sender=sender)
        texts = True
    block = f"Website request, {_stamp(now)}\nNeed: {dict(NEEDS).get(need) or 'not said'}\n"
    if address or city or zip_code:
        block += "Address: " + ", ".join(x for x in (address, city, zip_code) if x) + "\n"
    if message:
        block += f"They wrote: {message}\n"
    if answers:
        block += "Their answers:\n" + "".join(f"- {q}: {a}\n" for q, a in answers)
    block += f"Agreed to texts: {'yes' if texts else 'no'}" + (f" {tag}" if tag else "")
    existing = _find_open(number, email)
    customer = bool((number and text_consent._matches(number)) or (email and Contact.objects.filter(email__iexact=email).exists()))
    if existing:
        existing.notes = (existing.notes + "\n\n" if existing.notes else "") + block
        existing.follow_up_on = timezone.localdate(now)
        fields = ["notes", "follow_up_on", "updated_at"]
        if not existing.address and address:
            existing.address, existing.city, existing.zip_code = address, city, zip_code
            fields += ["address", "city", "zip_code"]
        existing.save(update_fields=fields)
        lead_alerts.mark(existing, now)
        return {"prospect": existing, "repeat": True, "texts": texts, "customer": customer}
    from . import routing
    p = Prospect.objects.create(name=name, phone=phone, email=email, address=address, city=city, zip_code=zip_code, source=SOURCE, interest=need,
                                notes=block, follow_up_on=timezone.localdate(now), assigned_to=routing.next_rep())
    lead_alerts.mark(p, now)
    return {"prospect": p, "repeat": False, "texts": texts, "customer": customer}


def log_call(prospect, user, outcome, text="", follow_up=None, now=None):
    """Add one dated line to the prospect's notes and move it along. Returns the line."""
    if outcome not in dict(OUTCOMES):
        raise LeadError("Pick what happened on the call.")
    who = (getattr(user, "get_full_name", lambda: "")() or getattr(user, "get_username", lambda: "")() or "someone").strip()
    line = f"{_stamp(now)}, {who}: {dict(OUTCOMES)[outcome]}." + (f" {text.strip()[:1000]}" if (text or "").strip() else "")
    prospect.notes = (prospect.notes + "\n" if prospect.notes else "") + line
    S = Prospect.Status
    if outcome in ("reached", "appointment") and prospect.status == S.NEW:
        prospect.status = S.CONTACTED
    if outcome in ("voicemail", "no_answer") and prospect.status == S.NEW:
        prospect.status = S.CONTACTED
    if outcome == "not_interested":
        prospect.status = S.NOT_A_FIT
        follow_up = None
    if follow_up:
        prospect.follow_up_on = follow_up
    elif outcome in ("voicemail", "no_answer") and (not prospect.follow_up_on or prospect.follow_up_on <= timezone.localdate(now)):
        prospect.follow_up_on = timezone.localdate(now) + timedelta(days=1)
    elif outcome in ("reached", "appointment") and prospect.follow_up_on and prospect.follow_up_on <= timezone.localdate(now):
        prospect.follow_up_on = None                      # they were spoken to; it leaves the call queue until a new follow-up is set
    if outcome == "wrong_number":
        prospect.follow_up_on = None
        prospect.status = S.CONTACTED if prospect.email else S.NOT_A_FIT
    fields = ["notes", "status", "follow_up_on", "updated_at"]
    if outcome in ("reached", "appointment", "not_interested", "wrong_number") and not prospect.sequence_stopped:
        prospect.sequence_stopped = True                  # a person is talking to them now: no more automatic emails
        fields.append("sequence_stopped")
    if not prospect.first_contact_at:
        prospect.first_contact_at = now or timezone.now()
        fields.append("first_contact_at")
    prospect.save(update_fields=fields)
    emp = Employee.objects.filter(user=user).first() if getattr(user, "pk", None) else None
    LeadLog.objects.create(prospect=prospect, employee=emp, who=who[:150], outcome=outcome, note=(text or "").strip()[:1000], at=now or timezone.now())
    return line


# --------------------------------------------------------------------------
# The Lead sources report
# --------------------------------------------------------------------------
def periods(today=None):
    """[(key, label, start, end)]; end None = today."""
    today = today or timezone.localdate()
    first = today.replace(day=1)
    last_month_end = first - timedelta(days=1)
    return [
        ("30", "Last 30 days", today - timedelta(days=30), today),
        ("90", "Last 90 days", today - timedelta(days=90), today),
        ("month", "This month", first, today),
        ("last_month", "Last month", last_month_end.replace(day=1), last_month_end),
        ("ytd", "This year", today.replace(month=1, day=1), today),
        ("last_year", "Last year", date_(today.year - 1, 1, 1), date_(today.year - 1, 12, 31)),
        ("all", "All time", date_(2000, 1, 1), today),
    ]


def date_(y, m, d):
    from datetime import date
    return date(y, m, d)


def _norm(src):
    return " ".join((src or "").split()).casefold()


def source_report(start, end):
    """
    One row per lead source, for leads that arrived between start and end (jobs by created date, prospects by created date).
    Sales and money follow those same jobs afterwards: a job counts as sold if it has a sold date, revenue is every payment on it so far.
    [{'source','prospects','converted','jobs','sold','sold_cents','close_rate','revenue_cents'}], biggest first, plus a totals row.
    """
    rows, names = {}, {}

    def row(src):
        k = _norm(src)
        names.setdefault(k, {})
        if (src or "").strip():
            names[k][src.strip()] = names[k].get(src.strip(), 0) + 1
        return rows.setdefault(k, {"prospects": 0, "converted": 0, "jobs": 0, "sold": 0, "sold_cents": 0, "revenue_cents": 0})

    for src, status in Prospect.objects.filter(created_at__date__gte=start, created_at__date__lte=end).values_list("source", "status"):
        r = row(src)
        r["prospects"] += 1
        r["converted"] += status == Prospect.Status.CONVERTED
    jobs = list(Job.objects.filter(created_at__date__gte=start, created_at__date__lte=end).values_list("pk", "lead_source", "sold_at", "contract_total_cents"))
    paid = dict(Payment.objects.filter(invoice__job_id__in=[j[0] for j in jobs]).values("invoice__job_id").annotate(t=Sum("amount_cents")).values_list("invoice__job_id", "t"))
    for pk, src, sold_at, total in jobs:
        r = row(src)
        r["jobs"] += 1
        if sold_at:
            r["sold"] += 1
            r["sold_cents"] += total or 0
        r["revenue_cents"] += paid.get(pk) or 0
    out = []
    for k, r in rows.items():
        best = max(names[k], key=names[k].get) if names.get(k) else "(no source)"
        r["source"] = best
        r["sold_dollars"], r["revenue_dollars"] = Decimal(r["sold_cents"]) / 100, Decimal(r["revenue_cents"]) / 100
        r["close_rate"] = (Decimal(r["sold"]) * 100 / r["jobs"]).quantize(Decimal("0.1")) if r["jobs"] else None
        out.append(r)
    out.sort(key=lambda r: (-(r["jobs"] + r["prospects"]), r["source"].casefold()))
    tot = {"source": "All sources", "prospects": 0, "converted": 0, "jobs": 0, "sold": 0, "sold_cents": 0, "revenue_cents": 0}
    for r in out:
        for f in ("prospects", "converted", "jobs", "sold", "sold_cents", "revenue_cents"):
            tot[f] += r[f]
    tot["sold_dollars"], tot["revenue_dollars"] = Decimal(tot["sold_cents"]) / 100, Decimal(tot["revenue_cents"]) / 100
    tot["close_rate"] = (Decimal(tot["sold"]) * 100 / tot["jobs"]).quantize(Decimal("0.1")) if tot["jobs"] else None
    return out, tot


def funnel(start, end):
    """The lead funnel for leads that arrived between start and end: how many reached each stage.
    [{'label','count','pct_of_first','pct_of_prev'}] plus the number marked not a fit. Estimates and sales follow the customers these leads became."""
    from django.db.models import Q
    ps = Prospect.objects.filter(created_at__date__gte=start, created_at__date__lte=end)
    S = Prospect.Status
    contacts = list(ps.filter(status=S.CONVERTED, converted_contact__isnull=False).values_list("converted_contact_id", flat=True))
    stages = [
        ("New leads", ps.count()),
        ("Reached or worked", ps.filter(Q(first_contact_at__isnull=False) | ~Q(status=S.NEW)).count()),
        ("Qualified", ps.filter(status__in=[S.QUALIFIED, S.CONVERTED]).count()),
        ("Became customers", ps.filter(status=S.CONVERTED).count()),
        ("Estimate sent", Job.objects.filter(primary_contact_id__in=contacts, estimates__status__in=["sent", "accepted"]).values("primary_contact_id").distinct().count() if contacts else 0),
        ("Sold", Job.objects.filter(primary_contact_id__in=contacts, sold_at__isnull=False).values("primary_contact_id").distinct().count() if contacts else 0),
    ]
    out, first, prev = [], stages[0][1], None
    for label, n in stages:
        out.append({"label": label, "count": n, "pct_of_first": round(n * 100 / first) if first else 0, "pct_of_prev": (round(n * 100 / prev) if prev else None) if prev is not None else None})
        prev = n
    return out, ps.filter(status=S.NOT_A_FIT).count()
