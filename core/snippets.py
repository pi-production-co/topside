"""
Snippets: saved call scripts, text messages and emails for working leads.

  starters()                  the few we start everyone with (written into the database by the migration; fully editable)
  render(snippet, prospect, brand, user)   the text with {first_name}, {name}, {address}, {company}, {phone}, {rep} filled in
  send_email(snippet, prospect, user)      sends an email snippet from Topside to the lead and writes it to the lead's history
Texts are never sent from here: a text is copied, so the rep sends it from their own phone (texts to leads need their own consent).
Pure data layer (no HTML) so it can be unit-tested.
"""
from types import SimpleNamespace

from django.utils import timezone

from . import datefmt as _datefmt
from . import branding, estimates, lead_sequence
from .models import LeadLog, Snippet

STARTERS = [
    ("First call", "script", "", "Hi, is this {first_name}? This is {rep} with {company}. You asked us about your roof, and I'm calling to get you on the schedule for a free inspection. "
     "Is it a leak, storm damage, or an older roof you're looking at replacing? ... What day this week works for us to come take a look?"),
    ("Voicemail", "script", "", "Hi {first_name}, this is {rep} with {company}. I'm returning your request about your roof. Give me a call back at {phone} and we'll find a time for a free inspection. Thanks!"),
    ("Text: just checked in", "text", "", "Hi {first_name}, it's {rep} with {company}. I tried to reach you about your roof inspection request. When is a good time to call? You can also reach us at {phone}."),
    ("Email: thanks for reaching out", "email", "Thanks for reaching out, {first_name}",
     "Hi {first_name},\n\nThanks for asking about your roof. I'd like to set up a free inspection at {address} so we can see what's going on and give you straight answers.\n\n"
     "Reply with a day that works, or call me at {phone}.\n\n{rep}\n{company}"),
    ("Email: after the estimate", "email", "Your estimate from {company}",
     "Hi {first_name},\n\nI wanted to check that you received your estimate and see if you have any questions. Happy to go over the options with you.\n\nYou can reach me at {phone}.\n\n{rep}\n{company}"),
]


def render(snippet, prospect, brand=None, user=None):
    """(subject, body) with the fields filled in."""
    brand = brand or branding.current()
    rep = ((getattr(user, "get_full_name", lambda: "")() or getattr(user, "first_name", "") or getattr(user, "get_username", lambda: "")() or "").strip().split(" ") or [""])[0] or "your estimator"
    values = {"{first_name}": (prospect.name or "").split(" ")[0] or "there", "{name}": prospect.name or "there", "{address}": prospect.address or "your property",
              "{company}": brand.company_name or "our company", "{phone}": brand.company_phone or "our office", "{rep}": rep}

    def fill(text):
        for k, v in values.items():
            text = text.replace(k, v)
        return text
    return fill(snippet.subject), fill(snippet.body)


class SnippetError(Exception):
    """Something the person can fix; the message is shown as-is."""


def send_email(snippet, prospect, user, now=None):
    now = now or timezone.now()
    if snippet.kind != Snippet.Kind.EMAIL:
        raise SnippetError("Only email snippets can be sent from here.")
    if not prospect.email:
        raise SnippetError("This lead has no email address.")
    if prospect.email_opt_out:
        raise SnippetError("This lead asked not to be emailed.")
    if not estimates.email_ready():
        raise SnippetError("Email is not set up on the server yet.")
    brand = branding.current()
    subject, body = render(snippet, prospect, brand, user)
    msg = lead_sequence.build_message(prospect, SimpleNamespace(subject=subject, body=body), brand)
    try:
        msg.send()
    except Exception as exc:                                     # noqa: BLE001
        raise SnippetError(estimates.mail_error_detail(exc)) from exc
    from .models import Employee
    emp = Employee.objects.filter(user=user).first() if getattr(user, "pk", None) else None
    who = (getattr(user, "get_full_name", lambda: "")() or getattr(user, "get_username", lambda: "")() or "someone").strip()
    LeadLog.objects.create(prospect=prospect, employee=emp, who=who[:150], outcome="email", note=msg.subject[:200], at=now)
    prospect.notes = (prospect.notes + "\n" if prospect.notes else "") + f"{_datefmt.md_clock(timezone.localtime(now))}, {who}: emailed them ({msg.subject})."
    prospect.save(update_fields=["notes", "updated_at"])
    return msg.subject
