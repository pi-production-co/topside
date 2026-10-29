"""
One lead, one history: everything that happened to a prospect, newest first.

Sources: the lead arriving, calls placed or taken through Topside (with the recording when there is one), calls logged by hand (Log a call),
the automatic emails, the team alert and nudge, and the lead becoming a customer. Written notes are shown beside the timeline, not inside it
(they hold the website request, merge lines and anything typed by hand).
Calls logged before release r225 exist only as lines in the notes, so they appear there rather than as timeline entries.
Pure data layer (no HTML) so it can be unit-tested.
"""
from . import leads
from .models import CallRecord, LeadEmail, LeadLog, SequenceSend, TextMessage

OUTCOME = {**dict(leads.OUTCOMES), "email": "Emailed them"}
THROUGH = "(through Topside)"


def _dur(seconds):
    m, s = divmod(int(seconds or 0), 60)
    return f"{m} min {s:02d} s" if m else f"{s} s"


def build(prospect):
    """[{'at','kind','icon','title','detail','who','audio'(call id or None)}] newest first."""
    ev = []
    interest = dict(prospect._meta.get_field("interest").choices).get(prospect.interest, "")
    came = "Lead came in" + (f" from {prospect.source}" if prospect.source else "")
    ev.append({"at": prospect.created_at, "kind": "created", "icon": "person_add", "title": came, "detail": f"Looking for: {interest}" if prospect.interest and interest else "", "who": "", "audio": None})
    logs = list(LeadLog.objects.filter(prospect=prospect).select_related("employee"))
    by_time = {l.at: l for l in logs if (l.note or "").startswith(THROUGH)}
    used = set()
    for c in CallRecord.objects.filter(prospect=prospect).select_related("employee"):
        out = c.direction == "out"
        if c.answered:
            res = f"answered, {_dur(c.duration_seconds)}"
        elif c.voicemail:
            res = "voicemail"
        else:
            res = "no answer"
        mate = by_time.get(c.started_at)
        if mate:
            used.add(mate.pk)
        ev.append({"at": c.started_at, "kind": "call", "icon": "call_made" if out else "call_received", "title": f"{'Called them' if out else 'They called'} ({res})",
                   "detail": OUTCOME.get(mate.outcome, "") if mate else "", "who": c.employee.name if c.employee_id else (mate.who if mate else ""), "audio": c.pk if c.has_recording else None,
                   "summary": c.call_summary, "transcript": c.transcript})
    for l in logs:
        if l.pk in used:
            continue
        ev.append({"at": l.at, "kind": "logged", "icon": "edit_note", "title": OUTCOME.get(l.outcome, l.outcome), "detail": l.note, "who": (l.employee.name if l.employee_id else l.who), "audio": None})
    for s in SequenceSend.objects.filter(prospect=prospect, result="sent").exclude(kind="text"):      # automatic texts show as texts below
        if s.kind == "call":
            ev.append({"at": s.sent_at, "kind": "reminder", "icon": "alarm", "title": f"Reminder to call them (step {s.step_number})", "detail": s.subject, "who": "", "audio": None})
        else:
            ev.append({"at": s.sent_at, "kind": "email", "icon": "forward_to_inbox", "title": f"Automatic email {s.step_number} sent", "detail": s.subject, "who": "", "audio": None})
    for m in LeadEmail.objects.filter(prospect=prospect).select_related("employee"):
        if m.direction == "out":
            ev.append({"at": m.received_at, "kind": "email_out", "icon": "send", "title": f"Emailed them: {m.subject or '(no subject)'}", "detail": m.body[:1500], "who": m.employee.name if m.employee_id else "", "audio": None})
        else:
            ev.append({"at": m.received_at, "kind": "reply", "icon": "mark_email_unread" if not m.seen else "drafts", "title": f"They emailed: {m.subject or '(no subject)'}", "detail": m.body[:1500],
                       "who": m.employee.name if m.employee_id else "", "audio": None, "reply": True})
    for t in TextMessage.objects.filter(prospect=prospect).select_related("employee"):
        if t.direction == "out":
            ev.append({"at": t.created_at, "kind": "text_out", "icon": "send", "title": "Texted them" + ("" if t.status == "sent" else " (did not send)"), "detail": t.body[:1500],
                       "who": t.employee.name if t.employee_id else "", "audio": None})
        else:
            ev.append({"at": t.created_at, "kind": "text_in", "icon": "sms", "title": "They texted", "detail": t.body[:1500], "who": "", "audio": None})
    if prospect.alerted_at:
        ev.append({"at": prospect.alerted_at, "kind": "alert", "icon": "notifications_active", "title": "Team alerted", "detail": "", "who": "", "audio": None})
    if prospect.nudged_at:
        ev.append({"at": prospect.nudged_at, "kind": "alert", "icon": "notification_important", "title": "Nudge sent: nobody had called yet", "detail": "", "who": "", "audio": None})
    if prospect.converted_at:
        ev.append({"at": prospect.converted_at, "kind": "converted", "icon": "check_circle", "title": "Became a customer", "detail": "", "who": "", "audio": None})
    ev.sort(key=lambda e: e["at"], reverse=True)
    return ev
