"""The writing helper (r247): a short summary of a lead from their history, and a first draft of an email or text reply.

Nothing is sent from here. A person reads every draft and sends it (or not). The lead's history leaves Topside for the same AI service
that writes out dictation and calls, so it is off until an owner ticks the box in Setup > Calling.
"""
from django.utils import timezone

from . import datefmt as _datefmt
from . import branding, lead_timeline, voice
from .models import CallSettings

MAX_EVENTS = 40

SUMMARY_PROMPT = ("You help the office staff of a roofing company. Below is everything recorded about one sales lead, oldest first. "
                  "Write a summary of 4 to 6 short lines: what they want, where things stand, anything that was promised or asked, and the best next step. "
                  "Use only what is written below. If something is unknown, say so. Plain words, no markdown, no greeting.")
DRAFT_PROMPT = ("You write messages for the office staff of a roofing company, in their voice: friendly, plain, brief, and honest. "
                "Below is everything recorded about one sales lead, oldest first. Write {what}. Use only facts from the history; never invent prices, dates, "
                "promises or insurance advice. {shape} Do not use emojis.")
EMAIL_SHAPE = "Start with a line 'Subject: ...', then a blank line, then the email body (under 120 words). Sign off with the first name 'the team' style used by the company; do not add a footer."
TEXT_SHAPE = "Write only the text message, under 280 characters, no subject, no sign-off beyond the company name if natural."


class AiError(Exception):
    """Something staff can read. The message is shown as-is."""


def enabled():
    return CallSettings.current().ai_assist and voice.enabled()


def history(prospect):
    """The lead's story as plain lines, oldest first."""
    events = lead_timeline.build(prospect)[:MAX_EVENTS]
    lines = []
    for e in reversed(events):
        when = _datefmt.md(timezone.localtime(e["at"]))
        bits = [e["title"]]
        if e.get("detail"):
            bits.append(e["detail"][:300])
        if e.get("summary"):
            bits.append("Call summary: " + e["summary"][:400])
        lines.append(f"{when}: " + " - ".join(bits))
    head = f"Lead: {prospect.name}. Status: {prospect.get_status_display()}."
    if prospect.interest:
        head += f" Looking for: {dict(prospect._meta.get_field('interest').choices).get(prospect.interest, '')}."
    if prospect.address:
        head += f" Address: {prospect.address}."
    if prospect.notes:
        head += "\nNotes:\n" + prospect.notes[-1500:]
    return head + "\n\nHistory:\n" + "\n".join(lines)


def _guard():
    if not enabled():
        raise AiError("The writing helper is turned off. An owner can turn it on in Setup > Calling.")


def summarize(prospect):
    _guard()
    try:
        text = voice.chat(SUMMARY_PROMPT, history(prospect), limit=1200)
    except voice.VoiceError as exc:
        raise AiError(str(exc)) from exc
    prospect.ai_summary = text
    prospect.ai_summary_at = timezone.now()
    prospect.save(update_fields=["ai_summary", "ai_summary_at"])
    return text


def draft(prospect, kind, instruction=""):
    """{'kind','subject','body'} for an email or a text."""
    _guard()
    if kind not in ("email", "text"):
        raise AiError("Pick email or text.")
    brand = branding.current()
    what = "a reply email" if kind == "email" else "a short text message"
    system = DRAFT_PROMPT.format(what=what, shape=EMAIL_SHAPE if kind == "email" else TEXT_SHAPE)
    user = f"Company: {brand.company_name or 'the company'}. Phone: {brand.company_phone or ''}.\n\n{history(prospect)}"
    if (instruction or "").strip():
        user += f"\n\nWhat the writer wants this message to do: {instruction.strip()[:300]}"
    try:
        out = voice.chat(system, user, limit=2000)
    except voice.VoiceError as exc:
        raise AiError(str(exc)) from exc
    subject, body = "", out
    if kind == "email":
        first, _, rest = out.partition("\n")
        if first.lower().startswith("subject:"):
            subject, body = first[8:].strip()[:200], rest.strip()
    else:
        body = body[:320]
    return {"kind": kind, "subject": subject, "body": body}
