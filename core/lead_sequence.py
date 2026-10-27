"""
Automatic emails to new leads: a short series (say day 0, day 3, day 10) that stops the moment a person talks to them.

Rules:
  - off until switched on; only prospects who arrived on or after the day it was switched on are emailed;
  - a prospect gets the next email once enough days have passed since they came in, one at a time, at least MIN_GAP_DAYS apart;
  - it stops for anyone who is not a fit, became a customer, was spoken with (or asked not to be contacted), asked to stop emails, or has no email address;
  - only between 8 AM and 6 PM company time, never on Sunday, at most MAX_PER_RUN per hourly run;
  - every email carries the company's name and address and a one-click unsubscribe link;
  - a failure is skipped and tried again next hour; nothing here ever raises.
"""
import logging
from datetime import datetime, time, timedelta
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.urls import reverse
from django.utils import timezone

from . import branding, estimates
from .models import LeadSequence, LeadSequenceStep, Prospect, SequenceSend

log = logging.getLogger(__name__)

OPEN_HOUR, CLOSE_HOUR = 8, 18
MAX_PER_RUN = 25
MAX_STEPS = 6
MIN_GAP_DAYS = 1
SALT = "lead-sequence-unsubscribe"

DEFAULT_STEPS = [
    (0, "Thanks for reaching out to {company}",
     "Hi {first_name},\n\nThanks for getting in touch with {company}. We would be glad to take a look at your roof. "
     "If you would like to set up a free estimate visit, just reply to this email or call us at {phone}.\n\nWe look forward to hearing from you."),
    (3, "Still thinking about your roof?",
     "Hi {first_name},\n\nI wanted to follow up on your roof. If you have questions about the process, the materials or the cost, reply here and we will answer them. "
     "If you are ready, we can book a visit this week.\n\nCall us any time on {phone}."),
    (10, "Should we keep your spot open?",
     "Hi {first_name},\n\nWe have not heard back, so this is our last note for now. If you still want an estimate from {company}, reply to this email or call {phone} and we will get you on the schedule.\n\nWishing you well."),
]


class SequenceError(Exception):
    pass


def current():
    seq = LeadSequence.current()
    if not seq.steps.exists():
        for days, subject, body in DEFAULT_STEPS:
            LeadSequenceStep.objects.create(sequence=seq, days_after=days, subject=subject, body=body)
    return seq


def save(enabled, rows, today=None):
    """rows = [(days, subject, body)]. Blank rows are dropped. Raises SequenceError with a message a person can read."""
    clean = []
    for days, subject, body in rows:
        subject, body = (subject or "").strip(), (body or "").strip()
        if not subject and not body and not str(days).strip():
            continue
        try:
            d = int(str(days).strip() or 0)
        except ValueError:
            raise SequenceError("Days must be a whole number.")
        if not 0 <= d <= 120:
            raise SequenceError("Days must be between 0 and 120.")
        if not subject or not body:
            raise SequenceError("Every email needs a subject and some text.")
        clean.append((d, subject[:200], body[:5000]))
    if len(clean) > MAX_STEPS:
        raise SequenceError(f"Up to {MAX_STEPS} emails.")
    if enabled and not clean:
        raise SequenceError("Add at least one email before turning this on.")
    if [c[0] for c in clean] != sorted({c[0] for c in clean}):
        raise SequenceError("Each email must be on a later day than the one before it.")
    seq = LeadSequence.current()
    if enabled and not seq.enabled:
        seq.enabled_on = today or timezone.localdate()
    seq.enabled = bool(enabled)
    seq.save()
    existing = list(seq.steps.all())
    for i, (d, subject, body) in enumerate(clean):
        if i < len(existing):                              # keep ids so the record of what was sent stays attached
            st = existing[i]
            st.days_after, st.subject, st.body = d, subject, body
            st.save()
        else:
            LeadSequenceStep.objects.create(sequence=seq, days_after=d, subject=subject, body=body)
    for st in existing[len(clean):]:
        st.delete()
    return seq


# --------------------------------------------------------------------------
# Who, and what
# --------------------------------------------------------------------------
def merge(text, prospect, brand):
    first = (prospect.name or "").split(" ")[0] or "there"
    return text.replace("{first_name}", first).replace("{company}", brand.company_name or "our company").replace("{phone}", brand.company_phone or "our office")


def stopped(prospect):
    return (prospect.email_opt_out or prospect.sequence_stopped or not prospect.email
            or prospect.status in (Prospect.Status.NOT_A_FIT, Prospect.Status.CONVERTED, Prospect.Status.QUALIFIED))


def unsubscribe_token(prospect):
    return signing.dumps(prospect.pk, salt=SALT)


def prospect_for(token):
    try:
        pk = signing.loads(token, salt=SALT)
    except signing.BadSignature:
        return None
    return Prospect.objects.filter(pk=pk).first()


def unsubscribe_url(prospect, request=None):
    path = reverse("sequence_unsubscribe", args=[unsubscribe_token(prospect)])
    base = getattr(settings, "PUBLIC_URL", "") or (request.build_absolute_uri("/").rstrip("/") if request else "")
    return base + path


def next_step(prospect, steps, sent_steps, last_sent, now):
    """The step due for this prospect, or None."""
    if stopped(prospect):
        return None
    for st in steps:
        if st.pk in sent_steps:
            continue
        if now - prospect.created_at < timedelta(days=st.days_after):
            return None
        if last_sent and now - last_sent < timedelta(days=MIN_GAP_DAYS):
            return None
        return st
    return None


def build_message(prospect, step, brand, request=None):
    body = merge(step.body, prospect, brand)
    link = unsubscribe_url(prospect, request)
    foot = f"\n\n--\n{brand.company_name}" + (f"\n{brand.company_address}" if brand.company_address else "") + f"\nDon't want these emails? Unsubscribe: {link}"
    _, addr = parseaddr(settings.DEFAULT_FROM_EMAIL)
    sender = formataddr((brand.company_name, addr or settings.DEFAULT_FROM_EMAIL)) if brand.company_name else (addr or settings.DEFAULT_FROM_EMAIL)
    msg = EmailMultiAlternatives(merge(step.subject, prospect, brand), body + foot, sender, [prospect.email],
                                 reply_to=[brand.company_email] if brand.company_email else None,
                                 headers={"List-Unsubscribe": f"<{link}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"})
    return msg


def preview(step, brand):
    """The email as a new lead named Sam would see it, for the setup page."""
    sample = Prospect(name="Sam Rivera", email="sam@example.com")
    return merge(step.subject, sample, brand), merge(step.body, sample, brand)


def _stamp(now):
    return timezone.localtime(now).strftime("%b %-d, %-I:%M %p")


def send_step(prospect, step, now=None, number=None):
    now = now or timezone.now()
    brand = branding.current()
    msg = build_message(prospect, step, brand)
    try:
        msg.send()
    except Exception as exc:                                     # noqa: BLE001
        raise SequenceError(estimates.mail_error_detail(exc)) from exc
    n = number or list(step.sequence.steps.all()).index(step) + 1
    SequenceSend.objects.create(prospect=prospect, step=step, step_number=n, sent_to=prospect.email, subject=msg.subject, sent_at=now)
    prospect.notes = (prospect.notes + "\n" if prospect.notes else "") + f"{_stamp(now)}, Topside: automatic email {n} sent ({msg.subject})."
    prospect.save(update_fields=["notes", "updated_at"])


def _open_now(now):
    local = timezone.localtime(now)
    return local.weekday() != 6 and OPEN_HOUR <= local.hour < CLOSE_HOUR


def run_auto(now=None):
    """The hourly job. Returns {'sent','failed','note'}."""
    now = now or timezone.now()
    out = {"sent": 0, "failed": 0, "note": ""}
    seq = LeadSequence.current()
    if not seq.enabled or not seq.enabled_on:
        out["note"] = "New lead emails are off."
        return out
    if not estimates.email_ready():
        out["note"] = "Email is not set up."
        return out
    if not _open_now(now):
        out["note"] = "Outside sending hours."
        return out
    steps = list(seq.steps.all())
    since = timezone.make_aware(datetime.combine(seq.enabled_on, time.min))
    sends = {}
    for ps, st, at in SequenceSend.objects.filter(prospect__created_at__gte=since).values_list("prospect_id", "step_id", "sent_at"):
        d = sends.setdefault(ps, {"steps": set(), "last": None})
        d["steps"].add(st)
        d["last"] = max(d["last"], at) if d["last"] else at
    for p in Prospect.objects.filter(created_at__gte=since).exclude(email="").order_by("created_at"):
        if out["sent"] + out["failed"] >= MAX_PER_RUN:
            out["note"] = "More are waiting; the rest go out next hour."
            break
        d = sends.get(p.pk, {"steps": set(), "last": None})
        st = next_step(p, steps, d["steps"], d["last"], now)
        if not st:
            continue
        try:
            send_step(p, st, now)
            out["sent"] += 1
        except SequenceError as exc:
            out["failed"] += 1
            log.info("Lead email skipped for prospect %s: %s", p.pk, exc)
        except Exception:                                        # noqa: BLE001
            out["failed"] += 1
            log.exception("Lead email failed for prospect %s", p.pk)
    return out


def stats():
    since = timezone.now() - timedelta(days=30)
    return {"sent_30": SequenceSend.objects.filter(sent_at__gte=since).count(),
            "unsubscribed": Prospect.objects.filter(email_opt_out=True).count(),
            "recent": list(SequenceSend.objects.select_related("prospect")[:15])}
