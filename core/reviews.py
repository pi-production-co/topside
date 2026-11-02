"""
Review requests: after a job is finished, ask the customer for a Google review.

The office page (Review requests) lists recently finished jobs that have not been asked yet. For each one the office can text
the customer (opens their own phone's texting app, or sends it from the CRM when Twilio is set up), or email them. The message
carries a private link to a thank-you page where the customer can open your Google review page, or tell you privately if
something wasn't right. Both choices are always shown, so nobody is steered away from leaving a public review.

Pure data layer (no HTML) so it can be unit-tested; the views are in core/views.py and core/review_views.py.
"""
import logging
import re
import secrets
import string
from datetime import timedelta
from email.utils import formataddr, parseaddr
from urllib.parse import quote

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from . import branding, estimate_share, estimates, sms, text_consent
from .models import REVIEW_DEFAULT, Communication, Invoice, Job, Note, ReviewRequest

log = logging.getLogger(__name__)

WINDOW_DAYS = 60            # finished jobs older than this are no longer listed as "ready"
REASK_DAYS = 14             # don't ask the same customer again sooner than this
RECENT_DAYS = 90
FEEDBACK_MAX = 2000
_BOTS = estimate_share._BOTS


class ReviewError(Exception):
    """Something the person can fix; the message is shown to them."""


def _first(job):
    return job.primary_contact.greeting_name


def render_message(job, link, brand=None):
    brand = brand or branding.current()
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    values = {"first_name": _first(job), "company": company or "our team", "link": link}
    template = (brand.review_message or "").strip() or REVIEW_DEFAULT
    try:
        text = string.Formatter().vformat(template, (), values).strip()
    except (ValueError, IndexError, KeyError):
        text = REVIEW_DEFAULT.format(**values)
    return re.sub(r"(?<!\.)\.\.(?!\.)", ".", text)


def ensure_request(job):
    req, _ = ReviewRequest.objects.get_or_create(job=job, defaults={"token": secrets.token_urlsafe(24)})
    return req


def public_url(req, request=None):
    path = reverse("review_public", args=[req.token])
    if request is not None:
        return request.build_absolute_uri(path)
    return (getattr(settings, "PUBLIC_URL", "") or "") + path        # r265: the automation has no request, and a link without the website address is useless in a text


def _balances(job_ids):
    """{job_id: what the customer still owes} for many jobs in four queries (not four per job)."""
    out = {}
    for inv in Invoice.objects.filter(job_id__in=list(job_ids)).exclude(status=Invoice.Status.VOID).exclude(status=Invoice.Status.DRAFT).prefetch_related("lines", "payments", "credits"):
        out[inv.job_id] = out.get(inv.job_id, 0) + max(inv.balance_cents, 0)
    return out


def _balance(job, bal=None):
    if bal is not None:
        return bal.get(job.pk, 0)
    total = 0
    for inv in job.invoices.exclude(status=Invoice.Status.VOID).exclude(status=Invoice.Status.DRAFT).prefetch_related("lines", "payments", "credits"):
        total += max(inv.balance_cents, 0)
    return total


def _eligible(today):
    return (Job.objects.select_related("primary_contact", "site", "stage")
            .filter(completed_at__isnull=False, completed_at__gte=today - timedelta(days=WINDOW_DAYS), completed_at__lte=today)
            .exclude(stage__key="lost").exclude(primary_contact__no_review=True))


def _row(job, req, request, brand, bal=None):
    contact = job.primary_contact
    link = public_url(req, request)
    message = render_message(job, link, brand)
    number = sms.normalize(contact.phone)
    email = (contact.email or "").strip()
    asked_ago = (timezone.now() - req.asked_at).days if req.asked_at else None
    return {
        "job": job, "req": req, "number": job.job_number or f"#{job.pk}", "customer": contact.name, "address": job.site.address,
        "phone": contact.phone, "email": email, "completed": job.completed_at, "days_ago": (timezone.localdate() - job.completed_at).days if job.completed_at else None,
        "balance": _balance(job, bal), "opted_out": contact.sms_opt_out, "can_text": bool(number) and not contact.sms_opt_out, "needs_consent": bool(number) and not contact.sms_opt_out and bool(text_consent.consent_block(contact, brand)), "can_email": bool(email),
        "message": message, "sms_link": f"sms:{number}?&body={quote(message)}" if number else "",
        "mail_link": f"mailto:{email}?subject={quote(default_subject(brand))}&body={quote(message)}" if email else "",
        "asked_ago": asked_ago, "too_soon": asked_ago is not None and asked_ago < REASK_DAYS,
        "state": _state(req), "state_label": STATE_TEXT[_state(req)],
    }


def _state(req):
    if req.feedback:
        return "feedback"
    if req.clicked_at:
        return "clicked"
    if req.opened_at:
        return "opened"
    return "waiting"


STATE_TEXT = {"waiting": "Not opened yet", "opened": "Opened the page", "clicked": "Went to your review page", "feedback": "Sent private feedback"}


def default_subject(brand):
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    return f"How did we do? - {company}" if company else "How did we do?"


def plan(request=None, today=None):
    """What the office page shows."""
    today = today or timezone.localdate()
    brand = branding.current(request)
    jobs = list(_eligible(today).order_by("-completed_at", "-id"))
    existing = {r.job_id: r for r in ReviewRequest.objects.filter(job_id__in=[j.pk for j in jobs])}
    since = timezone.now() - timedelta(days=RECENT_DAYS)
    asked_reqs = list(ReviewRequest.objects.select_related("job__primary_contact", "job__site", "job__stage").filter(status="asked", asked_at__gte=since).order_by("-asked_at"))
    skipped_reqs = list(ReviewRequest.objects.select_related("job__primary_contact", "job__site", "job__stage").filter(status="skipped").order_by("-updated_at")[:30])
    bal = _balances({j.pk for j in jobs} | {r.job_id for r in asked_reqs} | {r.job_id for r in skipped_reqs})
    ready = []
    for j in jobs:
        req = existing.get(j.pk)
        if req is None:
            req = ensure_request(j)
        if req.status == ReviewRequest.Status.PENDING:
            ready.append(_row(j, req, request, brand, bal))
    asked = [_row(r.job, r, request, brand, bal) for r in asked_reqs]
    skipped = [_row(r.job, r, request, brand, bal) for r in skipped_reqs]
    stats = {
        "asked": len(asked), "opened": sum(1 for a in asked if a["req"].opened_at), "clicked": sum(1 for a in asked if a["req"].clicked_at),
        "feedback": sum(1 for a in asked if a["req"].feedback),
    }
    return {"ready": ready, "asked": asked, "skipped": skipped, "stats": stats, "review_url": brand.review_url, "brand": brand,
            "window": WINDOW_DAYS, "since_days": RECENT_DAYS}


# --------------------------------------------------------------------------
# What the office can do
# --------------------------------------------------------------------------
def _checked(job_id, brand, channel_check=None):
    job = Job.objects.select_related("primary_contact", "site", "stage").filter(pk=job_id).first()
    if job is None:
        raise ReviewError("That job no longer exists. Refresh the page.")
    if not brand.review_url:
        raise ReviewError("Add your Google review link in Setup -> Branding first, so there is somewhere to send customers.")
    if job.primary_contact_id and job.primary_contact.no_review:
        raise ReviewError(f"{job.primary_contact.name} is marked Do not ask for reviews. Untick it on their customer page first.")
    req = ensure_request(job)
    if req.status == ReviewRequest.Status.SKIPPED:
        raise ReviewError("You chose not to ask this customer. Use 'Ask anyway' first.")
    if req.asked_at and (timezone.now() - req.asked_at).days < REASK_DAYS:
        raise ReviewError(f"This customer was asked {(timezone.now() - req.asked_at).days or 'less than 1'} day(s) ago. Wait {REASK_DAYS} days before asking again.")
    return job, req


def _mark(req, channel, user):
    req.status = ReviewRequest.Status.ASKED
    req.channel = channel
    req.asked_at = timezone.now()
    req.asked_by = user if getattr(user, "pk", None) else None
    req.asked_count += 1
    req.save(update_fields=["status", "channel", "asked_at", "asked_by", "asked_count", "updated_at"])


def text(job_id, user, send=False, request=None):
    """Record a review text. send=True sends it through Twilio; send=False means the person is texting it from their own phone."""
    brand = branding.current(request)
    job, req = _checked(job_id, brand)
    contact = job.primary_contact
    if contact.sms_opt_out:
        raise ReviewError(f"{contact.name} asked not to get texts.")
    if send and text_consent.consent_block(contact, brand):
        raise ReviewError(text_consent.consent_block(contact, brand))
    body = render_message(job, public_url(req, request), brand)
    if send:
        failure = None
        try:
            sms.send(contact.phone, body)
        except sms.SmsError as exc:
            failure = exc
        if failure:
            if failure.code == sms.OPTED_OUT_CODE:
                contact.sms_opt_out = True
                contact.save(update_fields=["sms_opt_out", "updated_at"])
            raise ReviewError(str(failure))
    elif not sms.normalize(contact.phone):
        raise ReviewError("That customer has no phone number that can receive texts.")
    _mark(req, ReviewRequest.Channel.TEXT, user)
    Communication.objects.create(job=job, contact=contact, channel="sms", direction="out", body=body, sent_at=timezone.now())
    return req


def email(job_id, user, send=False, request=None):
    brand = branding.current(request)
    job, req = _checked(job_id, brand)
    contact = job.primary_contact
    to = (contact.email or "").strip()
    if not to:
        raise ReviewError("That customer has no email address.")
    body = render_message(job, public_url(req, request), brand)
    subject = default_subject(brand)
    if send:
        if not estimates.email_ready():
            raise ReviewError("Email is not set up yet. Use 'Open in my email' instead.")
        name, addr = parseaddr(settings.DEFAULT_FROM_EMAIL)
        company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
        msg = EmailMultiAlternatives(subject, body, formataddr((company, addr or settings.DEFAULT_FROM_EMAIL)) if company else (addr or settings.DEFAULT_FROM_EMAIL), [to],
                                     reply_to=[brand.company_email] if brand.company_email else None)
        try:
            msg.send()
        except Exception as exc:                    # noqa: BLE001  network, wrong password, refused address
            raise ReviewError(f"The email could not be sent ({estimates.mail_error_detail(exc)}). Nothing was changed.") from exc
    _mark(req, ReviewRequest.Channel.EMAIL, user)
    Communication.objects.create(job=job, contact=contact, channel="email", direction="out", body=f"Review request to {to}.\nSubject: {subject}\n\n{body}", sent_at=timezone.now())
    return req


def skip(job_id, user=None):
    job = Job.objects.filter(pk=job_id).first()
    if job is None:
        raise ReviewError("That job no longer exists. Refresh the page.")
    req = ensure_request(job)
    req.status = ReviewRequest.Status.SKIPPED
    req.save(update_fields=["status", "updated_at"])
    return req


def unskip(job_id):
    job = Job.objects.filter(pk=job_id).first()
    if job is None:
        raise ReviewError("That job no longer exists. Refresh the page.")
    req = ensure_request(job)
    if req.status == ReviewRequest.Status.SKIPPED:
        req.status = ReviewRequest.Status.ASKED if req.asked_at else ReviewRequest.Status.PENDING
        req.save(update_fields=["status", "updated_at"])
    return req


# --------------------------------------------------------------------------
# What the customer can do
# --------------------------------------------------------------------------
def find(token):
    if not token or len(token) > 64:
        return None
    req = ReviewRequest.objects.select_related("job__primary_contact", "job__site").filter(token=token).first()
    if req is None or req.status != ReviewRequest.Status.ASKED:
        return None                                 # a link only works once we have actually asked
    return req


def record_view(req, request):
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        return False
    agent = (request.META.get("HTTP_USER_AGENT") or "").lower()
    if not agent or any(b in agent for b in _BOTS):
        return False
    now = timezone.now()
    ReviewRequest.objects.filter(pk=req.pk).update(view_count=F("view_count") + 1)
    ReviewRequest.objects.filter(pk=req.pk, opened_at__isnull=True).update(opened_at=now)
    return True


def record_click(req, request):
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        return
    ReviewRequest.objects.filter(pk=req.pk, clicked_at__isnull=True).update(clicked_at=timezone.now())


def send_feedback(req, message, name=""):
    message = str(message or "").replace("\r", "").strip()[:FEEDBACK_MAX]
    if len(message) < 3:
        raise ReviewError("Please type your message first.")
    if req.feedback_at and (timezone.now() - req.feedback_at) < timedelta(minutes=2):
        raise ReviewError("Your message was just sent. Thank you!")
    who = " ".join(str(name or "").split())[:120]
    job = req.job
    body = "Private feedback from the review page" + (f" ({who})" if who else "") + f":\n\n{message}"
    ReviewRequest.objects.filter(pk=req.pk).update(feedback=(req.feedback + "\n\n" if req.feedback else "") + message, feedback_at=timezone.now())
    Communication.objects.create(job=job, contact=job.primary_contact, channel=Communication.Channel.EMAIL, direction=Communication.Direction.IN, sent_at=timezone.now(), body=body)
    Note.objects.create(job=job, body="Customer sent private feedback after the review request. See the job's messages.")
    estimate_share.notify_staff(f"Customer feedback: {job.primary_contact.name} ({job.job_number or job.pk})", body + f"\n\nJob site: {job.site.address}\nPhone: {job.primary_contact.phone}")
    return True


# ---- photos on the customer's page (r252) ---------------------------------------
MAX_REVIEW_PHOTOS = 3


def photos(job):
    """Up to three of this customer's own job photos for their thank-you page: ones tagged "review" first, then "after"."""
    from .models import JobFile
    from .photos import tag_keys_of
    pics = list(JobFile.objects.filter(job=job, kind="photo").exclude(file="").order_by("taken_at", "created_at", "pk"))
    out = [p for p in pics if "review" in tag_keys_of(p)]
    out += [p for p in pics if "after" in tag_keys_of(p) and p not in out]
    return out[:MAX_REVIEW_PHOTOS]
