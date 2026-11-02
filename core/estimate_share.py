"""
The customer's online estimate: a private link they can open on a phone, then accept, decline or ask a question.

The link holds a long random token (anyone with the address can open it, nobody can guess it). It only works once the
estimate has been sent (emailed, or "Make link live" pressed). Accepting records the typed name and time, marks the other
Good/Better/Best options declined, sets the job's contract total, moves an early-stage job to Contracted, and files a
Contract, a note and (when mail is set up) an email to the office. Cost and margin are never part of this page.

Pure data layer (no HTML) so it can be unit-tested; core/estimate_views.py holds the views.
"""
import ipaddress
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from . import changelog

from . import branding, estimates
from .models import Communication, Contract, Estimate, Job, Note, StageDefinition

log = logging.getLogger(__name__)

NAME_MAX = 120
TEXT_MAX = 2000
QUESTIONS_PER_HOUR = 5
_BOTS = ("bot", "crawl", "spider", "preview", "facebookexternalhit", "slurp", "headless", "monitor", "scan")


class ShareError(Exception):
    """Something the customer or staff member can fix; the message is shown to them."""


# --------------------------------------------------------------------------
# The link
# --------------------------------------------------------------------------
def ensure_token(estimate):
    if not estimate.share_token:
        estimate.share_token = secrets.token_urlsafe(32)
        estimate.save(update_fields=["share_token", "updated_at"])
    return estimate.share_token


def new_token(estimate):
    """Replace the link. The old address stops working at once."""
    estimate.share_token = secrets.token_urlsafe(32)
    estimate.save(update_fields=["share_token", "updated_at"])
    return estimate.share_token


def public_url(estimate, request=None):
    path = reverse("estimate_public", args=[ensure_token(estimate)])
    return request.build_absolute_uri(path) if request is not None else path


def set_only(estimate, only):
    only = bool(only) and estimate.tier != Estimate.Tier.SINGLE
    if estimate.share_only != only:
        estimate.share_only = only
        estimate.save(update_fields=["share_only", "updated_at"])


def make_live(estimate, only=False):
    """Mark a draft as Sent so the link works. Returns True when something changed."""
    changed = False
    for e in estimates.group(estimate, only):
        if e.status == Estimate.Status.DRAFT:
            e.status = Estimate.Status.SENT
            changed = True
        if not e.sent_at:
            e.sent_at = timezone.now()
            changed = True
        e.save(update_fields=["status", "sent_at", "updated_at"])
    set_only(estimate, only)
    return changed


def find(token):
    """The estimate for a link, or None (unknown token, or not sent yet)."""
    if not token or len(token) > 64:
        return None
    est = Estimate.objects.select_related("job__primary_contact", "job__site", "job__stage").filter(share_token=token).first()
    if not est or not est.sent_at:
        return None
    return est


def members(estimate):
    return estimates.group(estimate, only=estimate.share_only)


def valid_until(estimate, brand):
    if not brand.estimate_valid_days:
        return None
    when = timezone.localdate(estimate.sent_at or estimate.created_at)
    return when + timedelta(days=brand.estimate_valid_days)


def state(estimate, brand=None, today=None):
    """
    'accepted' | 'declined' | 'expired' | 'open' for the whole set of options this link shows.
    Returns (state, the accepted estimate or None).
    """
    brand = brand or branding.current()
    today = today or timezone.localdate()
    group = [Estimate.objects.get(pk=e.pk) for e in members(estimate)]
    for e in group:
        if e.status == Estimate.Status.ACCEPTED:
            return "accepted", e
    if group and all(e.status == Estimate.Status.DECLINED for e in group):
        return "declined", None
    until = valid_until(estimate, brand)
    if until and today > until:
        return "expired", None
    return "open", None


def summary(estimate):
    """What the office sees about the link on the estimate page."""
    if not estimate.share_token or not estimate.sent_at:
        return {"live": False, "viewed": False, "text": "The customer link is not live yet."}
    accepted = Estimate.objects.filter(pk__in=[e.pk for e in members(estimate)], status=Estimate.Status.ACCEPTED).first()
    if accepted and accepted.decided_name:
        return {"live": True, "viewed": True, "text": f"Accepted online by {accepted.decided_name} on {_when(accepted.accepted_at)}."}
    if estimate.view_count:
        n = estimate.view_count
        return {"live": True, "viewed": True, "text": f"Opened {n} time{'s' if n != 1 else ''}. First {_when(estimate.first_viewed_at)}, last {_when(estimate.last_viewed_at)}."}
    return {"live": True, "viewed": False, "text": "Not opened yet."}


def _when(dt):
    if not dt:
        return ""
    dt = timezone.localtime(dt)
    return f"{dt:%b} {dt.day}, {dt.year} {dt:%I:%M %p}".replace(" 0", " ")


# --------------------------------------------------------------------------
# Who is looking
# --------------------------------------------------------------------------
def client_ip(request):
    for raw in (request.META.get("HTTP_CF_CONNECTING_IP"), (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0], request.META.get("REMOTE_ADDR")):
        raw = (raw or "").strip()
        try:
            return str(ipaddress.ip_address(raw))
        except ValueError:
            continue
    return None


def record_view(estimate, request):
    """Count a real customer opening the page: not staff, not link-preview robots."""
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        return False
    agent = (request.META.get("HTTP_USER_AGENT") or "").lower()
    if not agent or any(b in agent for b in _BOTS):
        return False
    now = timezone.now()
    Estimate.objects.filter(pk=estimate.pk).update(view_count=F("view_count") + 1, last_viewed_at=now)
    Estimate.objects.filter(pk=estimate.pk, first_viewed_at__isnull=True).update(first_viewed_at=now)
    return True


# --------------------------------------------------------------------------
# What the customer can do
# --------------------------------------------------------------------------
def _clean_text(text, limit):
    return str(text or "").replace("\r", "").strip()[:limit]


def _contracted_stage(job):
    stage = StageDefinition.objects.filter(key="contracted").first()
    if not stage or stage.pk == job.stage_id:
        return None
    from .pipeline import stage_applies
    if job.stage.key in ("lost", "complete", "invoiced", "paid") or job.stage.sort_order >= stage.sort_order or not stage_applies(stage, job):
        return None
    return stage


def accept(estimate, option_id, name, agreed, ip=None, brand=None, sign=None):
    with changelog.actor("Customer (online link)"):
        chosen = _accept(estimate, option_id, name, agreed, ip, brand)
    if sign:                                                # r271: a drawn signature makes a signed PDF on the job
        from . import esign
        esign.record(chosen, " ".join(str(name or "").split())[:NAME_MAX], sign, ip=ip, brand=brand)
    return chosen


def _accept(estimate, option_id, name, agreed, ip=None, brand=None):
    """The customer picks an option and types their name. Returns the accepted Estimate. Raises ShareError."""
    name = " ".join(str(name or "").split())[:NAME_MAX]
    if len(name) < 2:
        raise ShareError("Please type your full name to accept.")
    if not agreed:
        raise ShareError("Please tick the box to confirm you accept this estimate.")
    brand = brand or branding.current()
    with transaction.atomic():
        group = list(Estimate.objects.select_for_update().filter(pk__in=[e.pk for e in members(estimate)]))
        current, _ = state(estimate, brand)
        if current == "accepted":
            raise ShareError("This estimate was already accepted. Thank you!")
        if current == "declined":
            raise ShareError("This estimate was declined. Please call us if you changed your mind.")
        if current == "expired":
            raise ShareError("This estimate has expired. Please call us for an updated one.")
        chosen = next((e for e in group if str(e.pk) == str(option_id)), None)
        if chosen is None:
            raise ShareError("Please choose one of the options.")
        if not chosen.lines.exists():
            raise ShareError("This option has no line items yet. Please call us.")
        now = timezone.now()
        total = chosen.total_cents
        chosen.status = Estimate.Status.ACCEPTED
        chosen.accepted_at = now
        chosen.decided_name, chosen.decided_ip, chosen.accepted_total_cents = name, ip, total
        chosen.save(update_fields=["status", "accepted_at", "decided_name", "decided_ip", "accepted_total_cents", "updated_at"])
        for other in group:
            if other.pk != chosen.pk and other.status != Estimate.Status.DECLINED:
                other.status = Estimate.Status.DECLINED
                other.declined_at = now
                other.save(update_fields=["status", "declined_at", "updated_at"])
        job = Job.objects.select_related("stage", "primary_contact").get(pk=chosen.job_id)
        job.contract_total_cents = total
        if not job.sold_at:
            job.sold_at = timezone.localdate()
        job.save(update_fields=["contract_total_cents", "sold_at", "updated_at"])
        Contract.objects.create(job=job, estimate=chosen, signed_at=now, signer_name=name)
        label = chosen.get_tier_display() + " option" if chosen.tier != Estimate.Tier.SINGLE else "estimate"
        Note.objects.create(job=job, body=f"Customer accepted the {label} online ({estimates.number(chosen)}, {estimates.money(total)}), signed as \"{name}\".", pinned=False)
        stage = _contracted_stage(job)
        moved = False
        if stage:
            from .pipeline import PipelineError, move_job
            try:
                move_job(job, stage.pk)
                moved = True
            except PipelineError:
                pass
    notify_staff(f"Estimate accepted: {job.primary_contact.name} ({estimates.number(chosen)})",
                 f"{name} accepted the {label} for {job.primary_contact.name} at {job.site.address}.\nTotal: {estimates.money(total)}\n"
                 + ("The job was moved to Contracted.\n" if moved else "") + "\nOpen the job in the CRM to schedule it.")
    send_receipt(chosen, name, brand)
    return chosen


def decline(estimate, reason="", ip=None, brand=None):
    with changelog.actor("Customer (online link)"):
        return _decline(estimate, reason, ip, brand)


def _decline(estimate, reason="", ip=None, brand=None):
    brand = brand or branding.current()
    with transaction.atomic():
        group = list(Estimate.objects.select_for_update().filter(pk__in=[e.pk for e in members(estimate)]))
        current, _ = state(estimate, brand)
        if current == "accepted":
            raise ShareError("This estimate was already accepted.")
        if current == "declined":
            raise ShareError("This estimate was already declined.")
        now = timezone.now()
        for e in group:
            e.status = Estimate.Status.DECLINED
            e.declined_at = now
            e.decided_ip = ip
            e.save(update_fields=["status", "declined_at", "decided_ip", "updated_at"])
        job = estimate.job
        reason = _clean_text(reason, TEXT_MAX)
        Note.objects.create(job=job, body="Customer declined the estimate online." + (f"\nReason given: {reason}" if reason else ""))
    notify_staff(f"Estimate declined: {job.primary_contact.name} ({estimates.number(estimate)})",
                 f"{job.primary_contact.name} declined the estimate for {job.site.address}.\n" + (f"Reason: {reason}\n" if reason else ""))
    return group


def ask(estimate, message, from_name="", reply_to=""):
    """A question from the customer: saved on the job's communications, and the office is emailed."""
    message = _clean_text(message, TEXT_MAX)
    if len(message) < 3:
        raise ShareError("Please type your question first.")
    job = estimate.job
    hour_ago = timezone.now() - timedelta(hours=1)
    if Communication.objects.filter(job=job, direction=Communication.Direction.IN, body__startswith="Question from the online estimate", sent_at__gte=hour_ago).count() >= QUESTIONS_PER_HOUR:
        raise ShareError("You have sent several messages already. Please call us and we'll help right away.")
    who = " ".join(str(from_name or "").split())[:NAME_MAX]
    reply = " ".join(str(reply_to or "").split())[:120]
    body = "Question from the online estimate" + (f" ({who})" if who else "") + (f", reply to {reply}" if reply else "") + f":\n\n{message}"
    Communication.objects.create(job=job, contact=job.primary_contact, channel=Communication.Channel.EMAIL,
                                 direction=Communication.Direction.IN, sent_at=timezone.now(), body=body)
    notify_staff(f"Question about estimate {estimates.number(estimate)}: {job.primary_contact.name}", body + f"\n\nCustomer: {job.primary_contact.name}, {job.primary_contact.phone} {job.primary_contact.email}")
    return True


# --------------------------------------------------------------------------
# Email to the office / receipt to the customer (best effort: never block the customer)
# --------------------------------------------------------------------------
def notify_staff(subject, body):
    brand = branding.current()
    if not brand.company_email or not estimates.email_ready():
        return False
    try:
        send_mail(subject[:200], body, settings.DEFAULT_FROM_EMAIL, [brand.company_email], fail_silently=False)
        return True
    except Exception:                                  # noqa: BLE001  a mail problem must not undo an acceptance
        log.exception("Could not email the office about an estimate action")
        return False


def send_receipt(estimate, name, brand):
    to = (estimate.job.primary_contact.email or "").strip()
    if not to or not estimates.email_ready():
        return False
    company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
    body = (f"Hi {name.split(' ')[0]},\n\nThank you! We received your acceptance of estimate {estimates.number(estimate)} "
            f"for {estimates.money(estimate.accepted_total_cents or estimate.total_cents)}. We'll be in touch soon to schedule the work."
            + (f"\n\nIf you have questions, call {brand.company_phone}." if brand.company_phone else "") + (f"\n\n{company}" if company else ""))
    try:
        send_mail(f"We received your estimate acceptance" + (f" - {company}" if company else ""), body, settings.DEFAULT_FROM_EMAIL, [to],
                  fail_silently=False)
        return True
    except Exception:                                  # noqa: BLE001
        log.exception("Could not email the customer a receipt")
        return False
