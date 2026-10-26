"""
Messages to the customer when a job moves into a stage (Phase B of the growth milestone).

Setup > Customer messages: for each stage, whether to tell the customer, by text and/or email, and the wording. Everything is OFF until
someone ticks it. When a job enters a stage with a message turned on:
  - a text goes only to a customer who may be texted: agreed to texts (when the Branding rule is on), not marked Do not text, a usable mobile
    number, and texting set up;
  - an email goes only when the customer has an address and email is set up;
  - the same message never goes twice to the same job for the same stage (a job moved back and forth is not texted again);
  - every attempt, sent or not, is kept in StageMessageSent with the reason, and a sent message also shows in the customer's Messages & calls.
Nothing here can undo or block the stage move: any problem is recorded and the move stands. A message that has gone out cannot be taken back,
so moving a job by mistake and undoing it does not unsend it.

Pure data layer (no HTML) so it can be unit-tested.
"""
import logging

from django.core.mail import send_mail
from django.conf import settings
from django.utils import timezone

from . import branding, estimates, sms, text_consent
from .models import Communication, JobStageHistory, StageMessage, StageMessageSent

log = logging.getLogger(__name__)

TOKENS = ("first_name", "company", "address", "job_number", "stage")


def fill(template, job, stage, brand=None):
    """Swap the {words} in; anything else in braces is left exactly as typed (no code is ever run)."""
    brand = brand or branding.current()
    site = job.site
    values = {"first_name": job.primary_contact.greeting_name, "company": brand.company_name or "", "stage": stage.label,
              "address": ", ".join(p for p in (site.address, site.city) if p) if site else "", "job_number": job.job_number or ""}
    out = template or ""
    for k, v in values.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def example(sm):
    """A sample of what would go out, for the settings page."""
    class _C: greeting_name = "Pat"
    class _S: address, city = "12 Oak St", "Conway"
    class _J: primary_contact, site, job_number = _C, _S, "10042"
    brand = branding.current()
    return {"text": fill(sm.text_body, _J, sm.stage, brand), "subject": fill(sm.email_subject, _J, sm.stage, brand), "email": fill(sm.email_body, _J, sm.stage, brand)}


def _record(job, stage, channel, ok, note, to, body):
    return StageMessageSent.objects.create(job=job, stage=stage, channel=channel, ok=ok, note=note[:300], to=to[:254], body=body)


def _text(sm, job, contact, brand):
    channel = "sms"
    body = fill(sm.text_body, job, sm.stage, brand).strip()
    if not body:
        return _record(job, sm.stage, channel, False, "The text wording is empty.", "", "")
    if contact.sms_opt_out:
        return _record(job, sm.stage, channel, False, "Skipped: the customer is marked Do not text.", contact.phone, body)
    if text_consent.consent_block(contact, brand):
        return _record(job, sm.stage, channel, False, "Skipped: the customer has not agreed to texts.", contact.phone, body)
    if not sms.normalize(contact.phone):
        return _record(job, sm.stage, channel, False, "Skipped: no usable mobile number.", contact.phone, body)
    if not sms.configured():
        return _record(job, sm.stage, channel, False, "Skipped: texting is not set up yet.", contact.phone, body)
    try:
        sms.send(contact.phone, body)
    except sms.SmsError as exc:
        if exc.code == sms.OPTED_OUT_CODE:
            contact.sms_opt_out = True
            contact.save(update_fields=["sms_opt_out", "updated_at"])
        return _record(job, sm.stage, channel, False, f"Failed: {exc}", contact.phone, body)
    Communication.objects.create(job=job, contact=contact, channel="sms", direction="out", body=body, sent_at=timezone.now())
    return _record(job, sm.stage, channel, True, "Sent.", contact.phone, body)


def _email(sm, job, contact, brand):
    channel = "email"
    to = (contact.email or "").strip()
    subject = " ".join(fill(sm.email_subject, job, sm.stage, brand).split())[:150]
    body = fill(sm.email_body, job, sm.stage, brand).strip()
    if not subject or not body:
        return _record(job, sm.stage, channel, False, "The email subject or wording is empty.", to, body)
    if not to:
        return _record(job, sm.stage, channel, False, "Skipped: the customer has no email address.", "", body)
    if not estimates.email_ready():
        return _record(job, sm.stage, channel, False, "Skipped: email is not set up yet.", to, body)
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=False)
    except Exception as exc:                       # noqa: BLE001  a mail problem must never undo a stage move
        return _record(job, sm.stage, channel, False, f"Failed: {estimates.mail_error_detail(exc)}", to, body)
    Communication.objects.create(job=job, contact=contact, channel="email", direction="out", body=f"Subject: {subject}\n\n{body}", sent_at=timezone.now())
    return _record(job, sm.stage, channel, True, "Sent.", to, body)


def on_stage_change(history_id):
    """Called once a stage move is saved. Returns the attempts made (list of StageMessageSent). Never raises."""
    try:
        h = JobStageHistory.objects.select_related("job__primary_contact", "job__site", "to_stage").filter(pk=history_id).first()
        if not h or not h.from_stage_id:                       # a brand-new job entering its first stage is not a "change"
            return []
        sm = StageMessage.objects.filter(stage=h.to_stage, enabled=True).first()
        job = h.job
        if not sm or not job.primary_contact_id:
            return []
        brand = branding.current()
        done = []
        for channel, wanted, run in (("sms", sm.send_text, _text), ("email", sm.send_email, _email)):
            if not wanted or StageMessageSent.objects.filter(job=job, stage=sm.stage, channel=channel, ok=True).exists():
                continue
            done.append(run(sm, job, job.primary_contact, brand))
        return done
    except Exception:                                          # noqa: BLE001
        log.exception("Stage message failed for history %s", history_id)
        return []
