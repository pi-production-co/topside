"""
Text-message consent: the public sign-up page's logic and the rule "only text customers who agreed".

A customer who ticks the box on /texts/ is matched to their contact by phone number (or becomes a new contact),
the agreement is recorded (when, how, and the exact wording), and a confirmation text is sent. Verbal and written
agreements are recorded by staff on the contact. No HTML in here, so it can be unit-tested.
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import rate_limit, sms
from .models import Contact, TextSignup

IP_LIMIT_PER_HOUR = 6          # sign-ups from one connection
OVERALL_LIMIT_PER_HOUR = 60    # contact-form uses from everyone together (a bot that keeps changing address still stops here, and so does the staff email flood)
CONFIRM_ONCE_PER = timedelta(hours=24)   # one confirmation text per number per day, so the page can't be used to pester someone


class SignupError(Exception):
    """Something the person on the page can fix. The message is shown as-is."""


def sender_label(company, sender=""):
    """'Topside CRM for Summit Roofing' (or just the company when there is no separate sender name)."""
    sender = (sender or "").strip()
    return f"{sender} for {company}" if sender and sender.lower() != company.lower() else company


def wording(company, sender=""):
    who = f"{sender} on behalf of {company}" if (sender or "").strip() and sender.strip().lower() != company.lower() else company
    return (f"I agree to receive appointment reminders and job-related text messages from {who} at this number. "
            "Message frequency varies. Message and data rates may apply. Reply STOP to opt out or HELP for help. "
            "Consent is not a condition of any purchase.")


def confirmation_text(company, sender=""):
    return f"{sender_label(company, sender)}: You're signed up for appointment and job texts. Msg frequency varies. Msg & data rates may apply. Reply STOP to opt out, HELP for help."


def agreed(contact):
    return bool(contact.sms_consent_at)


def consent_block(contact, brand):
    """Why this customer must not be texted from here ('' if fine). Only the consent rule: the Do not text box is checked separately."""
    if getattr(brand, "texts_need_consent", False) and not agreed(contact):
        return f"{contact.name} has not agreed to get texts yet. They can sign up on the text sign-up page, or record a yes on their contact."
    return ""


def _matches(number):
    tail = number[-4:]
    return [c for c in Contact.objects.filter(phone__contains=tail) if sms.normalize(c.phone) == number]


def signup(name, phone, ip, company, now=None, sender=""):
    """Record one sign-up and send the confirmation. Returns {'created': bool, 'confirmation': str}. Raises SignupError."""
    now = now or timezone.now()
    name = " ".join(str(name or "").split())[:120]
    if not name:
        raise SignupError("Please enter your name.")
    number = sms.normalize(phone)
    if not number:
        raise SignupError("Please enter a mobile number we can text, like (501) 555-0123.")
    if ip and TextSignup.objects.filter(ip_address=ip, created_at__gte=now - timedelta(hours=1)).count() >= IP_LIMIT_PER_HOUR:
        raise SignupError("There have been a lot of sign-ups from this connection. Please try again in an hour, or call the office.")
    with transaction.atomic():
        found = _matches(number)
        created = not found
        if created:
            found = [Contact.objects.create(name=name, phone=str(phone).strip()[:40], preferred_contact=Contact.Channel.SMS, source="Text sign-up page",
                                            sms_consent_at=now, sms_consent_how="web")]
        else:
            for c in found:
                c.sms_consent_at = now
                c.sms_consent_how = "web"
                c.preferred_contact = Contact.Channel.SMS
                c.save(update_fields=["sms_consent_at", "sms_consent_how", "preferred_contact", "updated_at"])
        recent = TextSignup.objects.filter(phone=number, confirmation="sent", created_at__gte=now - CONFIRM_ONCE_PER).exists()
        status = "already_sent" if recent else "not_set_up"
        if not recent and sms.configured():
            try:
                sms.send(number, confirmation_text(company, sender))
                status = "sent"
                for c in found:                              # Twilio let this message through, so any earlier STOP no longer blocks us
                    if c.sms_opt_out:
                        c.sms_opt_out = False
                        c.save(update_fields=["sms_opt_out", "updated_at"])
            except sms.SmsError as exc:
                status = "blocked" if exc.code == sms.OPTED_OUT_CODE else "failed"
        TextSignup.objects.create(contact=found[0], name=name, phone=number, ip_address=ip or None, consent_text=wording(company, sender), confirmation=status)
    return {"created": created, "confirmation": status}


def contact_request(name, email, phone, consent, ip, company, sender="", now=None):
    """
    The public contact form (r180). Texting is a separate, optional choice: the form works with no phone and with the box unticked.
    Needs a name and at least one way to reach the person (email or phone). Ticking the box needs a mobile number.
    Returns {'texts': bool, 'confirmation': str}. Raises SignupError.
    """
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email
    name = " ".join(str(name or "").split())[:120]
    email = (email or "").strip()[:254]
    phone = (phone or "").strip()[:40]
    if not name:
        raise SignupError("Please enter your name.")
    if email:
        try:
            validate_email(email)
        except ValidationError:
            raise SignupError("That email address doesn't look right.")
    if not email and not phone:
        raise SignupError("Please give us an email address or a phone number so we can reach you.")
    if consent and not sms.normalize(phone):
        raise SignupError("To get texts, enter a mobile number we can text, like (501) 555-0123. Or leave the text box unticked.")
    if phone and not consent and not sms.normalize(phone):
        raise SignupError("That phone number doesn't look right. Check it, or leave it blank and give an email address.")
    try:
        rate_limit.hit("contact", ip, per_ip=IP_LIMIT_PER_HOUR, overall=OVERALL_LIMIT_PER_HOUR, now=now)
    except rate_limit.Limited as exc:
        if exc.scope == "ip":
            raise SignupError("There have been a lot of messages from this connection. Please try again in an hour, or call the office.")
        raise SignupError("There have been a lot of messages just now. Please try again in an hour, or call the office.")
    if consent:
        result = signup(name, phone, ip, company, now=now, sender=sender)
        c = _matches(sms.normalize(phone))[0]
        if email and not c.email:
            c.email = email
            c.save(update_fields=["email", "updated_at"])
        return {"texts": True, "confirmation": result["confirmation"]}
    found = _matches(sms.normalize(phone)) if phone else []
    if not found and email:
        found = list(Contact.objects.filter(email__iexact=email)[:1])
    if found:
        c = found[0]
        changed = []
        if email and not c.email:
            c.email, _ = email, changed.append("email")
        if phone and not c.phone:
            c.phone, _ = phone, changed.append("phone")
        if changed:
            c.save(update_fields=changed + ["updated_at"])
    else:
        c = Contact.objects.create(name=name, phone=phone, email=email, source="Website contact form",
                                   preferred_contact=Contact.Channel.EMAIL if email else Contact.Channel.CALL)
    return {"texts": False, "confirmation": ""}
