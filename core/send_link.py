"""
Send a customer link by email or text from the app (r174).

One place for the sending rules, used for the project timeline, checklist, inspection report, estimate and invoice links:
- the link is made live (an estimate or invoice draft becomes Sent) only after the message goes out;
- a text respects the customer's Do-not-text box and the consent rule, and needs Twilio;
- every send is saved on the job's communications, so the office can see what the customer was sent.
The estimate and invoice pages keep their richer email forms; this adds a text button there. Tests swap `sms.send` and the mail backend.
"""
import logging
from dataclasses import dataclass
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.urls import reverse
from django.utils import timezone

from . import branding, estimates, sms, text_consent
from .models import Communication

log = logging.getLogger(__name__)
KINDS = ("timeline", "checklist", "inspection", "estimate", "invoice", "change_order", "portal")


class SendLinkError(Exception):
    """A reason nothing was sent. The message is shown as-is."""


@dataclass
class Target:
    kind: str
    obj: object
    job: object
    label: str                   # "project timeline", "checklist" ...
    path: str                    # the customer's address, relative
    activate: object             # called after a successful send: makes the link live


def _check_user(kind, obj, user):
    from . import checklists, inspections, phases
    ok = {
        "timeline": lambda: phases.may_edit(user) and user.has_perm("core.change_job"),
        "checklist": lambda: user.has_perm("core.change_jobchecklist") and checklists.can_view(user, obj.job),
        "inspection": lambda: inspections.may_edit(user, obj.job),
        "estimate": lambda: user.has_perm("core.change_estimate"),
        "invoice": lambda: user.has_perm("core.change_invoice"),
        "change_order": lambda: user.has_perm("core.change_changeorder"),
        "portal": lambda: user.has_perm("core.change_job"),
    }[kind]()
    return bool(ok)


def target(kind, pk):
    """The thing being sent, or None when it does not exist."""
    from . import checklist_share, estimate_share, inspections, invoice_share, timeline_share
    from .models import ChangeOrder, Estimate, Inspection, Invoice, Job, JobChecklist
    if kind == "portal":
        from . import portal
        job = Job.objects.select_related("primary_contact", "site").filter(pk=pk).first()
        return job and Target(kind, job, job, "customer portal", "", lambda: portal.turn_on(job))
    if kind == "timeline":
        job = Job.objects.select_related("primary_contact", "site").filter(pk=pk).first()
        if not job:
            return None
        return Target(kind, job, job, "project timeline", "", lambda: timeline_share.turn_on(job))
    if kind == "checklist":
        cl = JobChecklist.objects.select_related("job__primary_contact", "job__site").filter(pk=pk).first()
        return cl and Target(kind, cl, cl.job, "checklist", "", lambda: checklist_share.turn_on(cl))
    if kind == "inspection":
        i = Inspection.objects.select_related("job__primary_contact", "job__site").filter(pk=pk).first()
        return i and Target(kind, i, i.job, "inspection report", "", lambda: inspections.turn_on(i))
    if kind == "estimate":
        e = Estimate.objects.select_related("job__primary_contact", "job__site").filter(pk=pk).first()
        return e and Target(kind, e, e.job, "estimate", "", lambda: estimate_share.make_live(e))
    if kind == "invoice":
        inv = Invoice.objects.select_related("job__primary_contact", "job__site").filter(pk=pk).first()
        return inv and Target(kind, inv, inv.job, "invoice", "", lambda: invoice_share.make_live(inv))
    if kind == "change_order":
        from . import change_orders
        c = ChangeOrder.objects.select_related("job__primary_contact", "job__site").filter(pk=pk).first()
        return c and Target(kind, c, c.job, "change order", "", lambda: change_orders.make_live(c))
    return None


def _path(t):
    """The customer's address for this thing. Makes the token if there is none yet (the link is not live until activate runs)."""
    from . import checklist_share, estimate_share, inspections, invoice_share, timeline_share
    k, o = t.kind, t.obj
    if k == "portal":
        from . import portal
        return reverse("portal_public", args=[o.portal_token or portal.turn_on(o)])
    if k == "timeline":
        return reverse("timeline_public", args=[o.timeline_token or timeline_share.turn_on(o)])
    if k == "checklist":
        return reverse("checklist_public", args=[o.share_token or checklist_share.turn_on(o)])
    if k == "inspection":
        return reverse("inspection_public", args=[o.share_token or inspections.turn_on(o)])
    if k == "estimate":
        return reverse("estimate_public", args=[estimate_share.ensure_token(o)])
    if k == "change_order":
        from . import change_orders
        return reverse("change_order_public", args=[change_orders.ensure_token(o)])
    return reverse("invoice_public", args=[invoice_share.ensure_token(o)])


def _first(name):
    return (name or "").split(" ")[0] or "there"


def default_message(t, via, request=None):
    """The words that go before the link. Short for a text."""
    brand = branding.current(request)
    company = branding.site_title(request)
    first = t.job.primary_contact.greeting_name
    what = {"timeline": "the schedule for the work", "checklist": "the checklist for the work", "inspection": "the report from your roof inspection",
            "estimate": "your estimate", "invoice": "your invoice", "change_order": "a change order for the work", "portal": "your project page"}[t.kind]
    if via == "sms":
        who = text_consent.sender_label(company, getattr(brand, "text_sender_name", "") or "")
        return f"{who}: Hi {first}, here is {what}" + (" at " + t.job.site.address if t.kind in ("timeline", "checklist", "portal") else "") + ":"
    where = f" at {t.job.site.address}" if t.kind in ("timeline", "checklist", "inspection", "portal") else ""
    extra = {"timeline": " You can open it any time to see how the work is going.", "checklist": " You can open it any time to see what has been done.",
             "inspection": " It lists what we found and what we recommend.", "estimate": " You can read it online and accept it there.", "change_order": " It explains the extra work and the cost. You can approve it online or call us with questions.", "portal": " Everything for your job is in one place: estimates, invoices, the schedule and reports. Keep this link and open it any time.", "invoice": " You can see what is owed and print a copy."}[t.kind]
    phone = brand.company_phone
    tail = f"\n\nQuestions? {'Call ' + phone + ' or just ' if phone else 'Just '}reply to this email.\n\nThank you,\n{company}"
    return f"Hi {first},\n\nHere is {what}{where}.{extra}{tail}"


def default_subject(t, request=None):
    company = branding.site_title(request)
    word = {"timeline": "project timeline", "checklist": "checklist", "inspection": "roof inspection report", "estimate": "estimate", "invoice": "invoice", "change_order": "change order", "portal": "project page"}[t.kind]
    return f"Your {word} from {company}"


def _url(t, request):
    p = _path(t)
    if request is not None:
        return request.build_absolute_uri(p)
    return (getattr(settings, "PUBLIC_URL", "") or "") + p          # r265: automations have no request


def _log(t, channel, to, body):
    Communication.objects.create(job=t.job, contact=t.job.primary_contact, channel=channel, direction=Communication.Direction.OUT, sent_at=timezone.now(), by_staff=True,
                                 body=f"Sent the link to the {t.label} by {'email' if channel == 'email' else 'text'} to {to}.\n\n{body}")


def _ready(t):
    """A change order can only be sent while it is a priced draft or still waiting (an approved or void one has no use for the link)."""
    if t.kind == "change_order":
        o = t.obj
        if o.status not in ("draft", "sent"):
            raise SendLinkError("This change order is already decided, so there is nothing to send for approval.")
        if not o.lines.exists() or o.total_cents <= 0:
            raise SendLinkError("Add at least one priced line to the change order before sending it.")


def send_email(t, to, subject, message, request=None):
    """Email the link. Raises SendLinkError; nothing changes when it fails."""
    _ready(t)
    if not estimates.email_ready():
        raise SendLinkError("Email is not set up yet. Ask whoever runs the CRM to add the mail settings.")
    to = (to or "").strip()
    try:
        validate_email(to)
    except ValidationError:
        raise SendLinkError("That doesn't look like an email address.")
    link = _url(t, request)
    subject = " ".join((subject or "").split())[:200] or default_subject(t, request)
    message = (message or "").strip() or default_message(t, "email", request)
    brand = branding.current(request)
    company = branding.site_title(request)
    from django.template.loader import render_to_string
    html = render_to_string("core/link_email.html", {"message": message, "link": link, "label": t.label, "company": company, "color": brand.primary_color or branding.STOCK_COLOR})
    _, addr = parseaddr(settings.DEFAULT_FROM_EMAIL)
    sender = formataddr((company, addr or settings.DEFAULT_FROM_EMAIL)) if company else (addr or settings.DEFAULT_FROM_EMAIL)
    msg = EmailMultiAlternatives(subject, f"{message}\n\nOpen the {t.label}: {link}\n", sender, [to], reply_to=[brand.company_email] if brand.company_email else None)
    msg.attach_alternative(html, "text/html")
    try:
        msg.send()
    except Exception as exc:
        log.warning("Link email failed: %s", estimates.mail_error_detail(exc))
        raise SendLinkError(f"The email could not be sent ({estimates.mail_error_detail(exc)}). Nothing was changed.") from exc
    _activate(t)
    _log(t, "email", to, f"Subject: {subject}\n\n{message}\n{link}")
    return link


def send_text(t, to, message, request=None):
    """Text the link. Respects the Do-not-text box and the consent rule. Raises SendLinkError; nothing changes when it fails."""
    _ready(t)
    if not sms.configured():
        raise SendLinkError("Texting is not set up yet. Email it, or copy the link and send it yourself.")
    contact = t.job.primary_contact
    if contact.sms_opt_out:
        raise SendLinkError(f"{contact.name} asked not to get texts.")
    held = text_consent.consent_block(contact, branding.current(request))
    if held:
        raise SendLinkError(held)
    number = sms.normalize(to)
    if not number:
        raise SendLinkError("That phone number can't receive texts.")
    link = _url(t, request)
    body = f"{(message or '').strip() or default_message(t, 'sms', request)} {link}"[:700]
    try:
        sms.send(number, body)
    except sms.SmsError as exc:
        raise SendLinkError(str(exc)) from exc
    _activate(t)
    _log(t, "sms", number, body)
    return link


def _activate(t):
    try:
        t.activate()
    except Exception as exc:                           # the message is already out; do not turn it into an error for the office
        log.warning("Could not make the %s link live after sending: %s", t.kind, exc)


def form_context(kind, obj, request, show_email=True):
    """What the shared send form needs on a page."""
    t = target(kind, obj.pk)
    c = t.job.primary_contact
    return {
        "kind": kind, "pk": obj.pk, "show_email": show_email and estimates.email_ready() or False, "email_missing": show_email and not estimates.email_ready(),
        "can_text": sms.configured(), "to_email": c.email or "", "to_phone": c.phone or "", "subject": default_subject(t, request),
        "msg_email": default_message(t, "email", request), "msg_sms": default_message(t, "sms", request), "opt_out": bool(c.sms_opt_out),
        "hold": text_consent.consent_block(c, branding.current(request)), "contact_name": c.name, "show_email_form": show_email,
    }
