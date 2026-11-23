"""
Estimate follow-ups: which sent estimates have had no answer for a while, and a one-click reminder email.

A "proposal" is one (job, version): the Good/Better/Best options of a version are alternatives, so the customer
gets one reminder for the set, not one per option. A proposal is due when it was sent, nobody accepted or
declined any option, the job is not lost, and the last time we were in touch about it (sent, or reminded) was
at least DEFAULT_DAYS days ago. Reminders are kept as a note on the job's communications, which is also how
they are counted. Pure data layer so it can be tested; the page is in core/estimate_workflow_views.py.
"""
from datetime import timedelta
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone

from . import branding, estimate_share as share, estimates
from .models import Communication, Estimate

DEFAULT_DAYS = 5
CHOICES = (3, 5, 7, 14)
MIN_GAP_DAYS = 2                 # never remind the same proposal twice within this many days (double-clicks, two staff)
PREFIX = "Follow-up reminder for estimate "


class FollowUpError(Exception):
    pass


def _reminders(job_ids):
    out = {}
    for job_id, sent_at, body in Communication.objects.filter(job_id__in=job_ids, direction="out", body__startswith=PREFIX).values_list("job_id", "sent_at", "body"):
        out.setdefault(job_id, []).append((sent_at, body))
    return out


def due(days=DEFAULT_DAYS, now=None, since=None):
    """Rows for proposals waiting on an answer, longest-waiting first. `since` (a datetime) leaves out estimates sent before it."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=days)
    groups = {}
    base = Estimate.objects.filter(sent_at__isnull=False).exclude(job__stage__key="lost")
    if since is not None:
        base = base.filter(sent_at__gte=since)
    # Only a proposal with an estimate still waiting for an answer, sent at or before the cutoff, can be due. Look at those jobs, not every estimate ever sent
    # (the company has thousands; this runs every time the Estimates page opens).
    job_ids = list(base.filter(status=Estimate.Status.SENT, sent_at__lte=cutoff).values_list("job_id", flat=True).distinct())
    qs = base.filter(job_id__in=job_ids).select_related("job__primary_contact", "job__site", "job__stage").prefetch_related("lines")
    for e in qs.order_by("id"):
        groups.setdefault((e.job_id, e.version), []).append(e)
    reminded = _reminders({k[0] for k in groups})
    brand = branding.current()
    today = timezone.localtime(now).date()                        # relative to `now`, not the real clock, so a simulated run checks expiry consistently
    rows = []
    for (job_id, version), g in groups.items():
        if any(e.status in (Estimate.Status.ACCEPTED, Estimate.Status.DECLINED) for e in g):
            continue
        sent = [e for e in g if e.status == Estimate.Status.SENT]
        if not sent:
            continue
        first_sent = min(e.sent_at for e in sent)
        tag = estimates.number(sent[0])
        mine = [t for t, body in reminded.get(job_id, []) if body.startswith(PREFIX + tag)]
        last_touch = max([first_sent] + mine)
        if last_touch > cutoff:
            continue
        job = sent[0].job
        c = job.primary_contact
        viewed = [e.last_viewed_at for e in sent if e.last_viewed_at]
        rows.append({
            "estimate": sent[0], "number": tag, "job": job, "customer": c.name, "greeting": c.greeting_name, "address": job.site.address,
            "email": (c.email or "").strip(), "phone": c.phone,
            "total": estimates.money(max(e.total_cents for e in sent)), "total_cents": max(e.total_cents for e in sent),
            "sent_days": (now - first_sent).days, "since_touch": (now - last_touch).days,
            "opened": sum(e.view_count for e in sent), "last_viewed": max(viewed) if viewed else None,
            "reminders": len(mine), "last_reminder": max(mine) if mine else None,
            "expired": bool((u := share.valid_until(sent[0], brand)) and today > u),
        })
    rows.sort(key=lambda r: (-r["since_touch"], -r["total_cents"]))
    return rows


def default_message(row, brand):
    first = row.get("greeting") or (row["customer"] or "").split(" ")[0] or "there"
    contact = f"call {brand.company_phone} or " if getattr(brand, "company_phone", "") else ""
    return (f"Hi {first},\n\nI wanted to check in on the roof estimate for {row['address']}. "
            f"If you have any questions, or want to change anything, {contact}just reply to this email and we'll take care of it.")


def send_reminder(estimate, user, request=None, message=""):
    """Emails the customer a short reminder with the link to the estimate. Raises FollowUpError with a plain reason."""
    if not estimates.email_ready():
        raise FollowUpError("Email is not set up yet. Ask whoever runs the CRM to add the mail settings.")
    row = next((r for r in due(0) if r["estimate"].pk == estimate.pk or (r["job"].pk == estimate.job_id and r["estimate"].version == estimate.version)), None)
    if row is None:
        raise FollowUpError("That estimate is not waiting on an answer any more.")
    if not row["email"]:
        raise FollowUpError("This customer has no email address on file. Call or text them instead.")
    if row["last_reminder"] and timezone.now() - row["last_reminder"] < timedelta(days=MIN_GAP_DAYS):
        raise FollowUpError("A reminder was already sent a moment ago.")
    brand = branding.current(request)
    body = (message or "").strip() or default_message(row, brand)
    link = share.public_url(row["estimate"], request)
    text = f"{body}\n\nView, accept or ask a question online: {link}\n\nThank you" + (f",\n{brand.company_name}" if brand.company_name else ".")
    subject = "Checking in on your roof estimate" + (f" from {brand.company_name}" if brand.company_name else "")
    _, addr = parseaddr(settings.DEFAULT_FROM_EMAIL)
    sender = formataddr((brand.company_name, addr or settings.DEFAULT_FROM_EMAIL)) if brand.company_name else (addr or settings.DEFAULT_FROM_EMAIL)
    msg = EmailMultiAlternatives(subject, text, sender, [row["email"]], reply_to=[brand.company_email] if brand.company_email else None)
    try:
        msg.send()
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Follow-up email failed: %s", estimates.mail_error_detail(exc))
        raise FollowUpError(f"The email could not be sent ({estimates.mail_error_detail(exc)}). Nothing was changed.") from exc
    who = (user.get_full_name() or user.get_username()) if user else "Topside"
    Communication.objects.create(job=row["job"], contact=row["job"].primary_contact, channel=Communication.Channel.EMAIL,
                                 direction=Communication.Direction.OUT, sent_at=timezone.now(), by_staff=user is not None,
                                 body=f"{PREFIX}{row['number']} sent to {row['email']} by {who}.\n\n{body}")
    return row
