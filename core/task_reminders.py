"""
Morning task reminders: each person gets one email (and, if they chose it, one text) listing their overdue and due-today tasks.

Two ways to send, same rules:
  * automatically: `python manage.py send_reminders` (the hourly Render job, which also sends visit reminders), once it is past the
    "send from" hour in Setup > Branding and "Send task reminders" is ticked
  * by hand: the "Send me my tasks now" button on My tasks (sends to the person pressing it, any time)

Rules, checked every time:
  * only active people with something overdue or due today; a person with nothing due gets nothing
  * email goes to the Email on the employee (or their login's email); it is skipped, not faked, when mail is not set up
  * a text goes only to someone who ticked "Text me my task list", through the same Twilio number as customer texts; a reply of STOP turns it off
  * one email and one text per person per day; a failed send is tried again by the next hourly run, up to 3 tries a day
  * a button press never counts as the day's reminder, so the morning run still goes out

Pure Python plus the ORM (no HTML) so it can be unit-tested; mail goes through Django, texts through core/sms.py.
"""
import logging
from datetime import timedelta
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from . import branding, estimates, sms
from .models import Employee, Task, TaskReminder

log = logging.getLogger(__name__)
MAX_TRIES = 3


def email_for(emp):
    return (emp.email or (emp.user.email if emp.user_id else "") or "").strip()


def lists_for(emp, today):
    """([overdue], [due today]) open tasks for this person, each in due-date order."""
    rows = list(Task.objects.filter(assigned_to=emp, done_at__isnull=True, due_on__lte=today).exclude(pk__in=Task.blocked_by.through.objects.filter(to_task__done_at__isnull=True).values("from_task_id")).select_related("job__primary_contact").order_by("due_on", "id"))      # not the ones still waiting on another task
    return [t for t in rows if t.due_on < today], [t for t in rows if t.due_on == today]


def _day(d):
    return f"{d:%a %b} {d.day}"


def _line(t, late=False):
    bits = [f"- {t.title}"]
    if t.job_id:
        bits.append(f" ({t.job.job_number}{' ' + t.job.primary_contact.name if t.job.primary_contact_id else ''})")
    if late:
        bits.append(f", was due {_day(t.due_on)}")
    return "".join(bits)


def counts_phrase(over, today_n):
    parts = []
    if over:
        parts.append(f"{over} overdue")
    if today_n:
        parts.append(f"{today_n} due today")
    return ", ".join(parts)


def link():
    base = getattr(settings, "PUBLIC_URL", "")
    return f"{base}{reverse('tasks')}" if base else ""


def email_message(emp, overdue, due_today, brand, today):
    first = (emp.name or "").split(" ")[0] or "there"
    subject = f"Your tasks for {_day(today)}: {counts_phrase(len(overdue), len(due_today))}"
    parts = [f"Hi {first},", ""]
    if overdue:
        parts += ["Overdue:"] + [_line(t, late=True) for t in overdue] + [""]
    if due_today:
        parts += ["Due today:"] + [_line(t) for t in due_today] + [""]
    url = link()
    parts.append(f"Tick them off in Topside: {url}" if url else "Tick them off in Topside under My tasks.")
    if brand.company_name:
        parts += ["", brand.company_name]
    return subject, "\n".join(parts)


def text_message(emp, over, today_n, brand):
    who = brand.company_name or "Topside"
    url = link()
    return f"{who}: you have {counts_phrase(over, today_n)}. " + (f"{url} " if url else "Open Topside > My tasks. ") + "Reply STOP to opt out."


def _sent_today(emp, day, channel):
    return TaskReminder.objects.filter(employee=emp, day=day, channel=channel, status="sent", manual=False).exists()


def _tries_today(emp, day, channel):
    return TaskReminder.objects.filter(employee=emp, day=day, channel=channel, manual=False).count()


def _record(emp, day, channel, status, to, over, today_n, manual, error=""):
    return TaskReminder.objects.create(employee=emp, day=day, channel=channel, status=status, to=to[:200], overdue=over, due_today=today_n, manual=manual, error=error[:300])


def _send_email(emp, day, overdue, due_today, brand, manual):
    to = email_for(emp)
    if not emp.task_email:
        return "off"
    if not to:
        return "no address"
    if not estimates.email_ready():
        return "not set up"
    if not manual and (_sent_today(emp, day, "email") or _tries_today(emp, day, "email") >= MAX_TRIES):
        return "already"
    subject, body = email_message(emp, overdue, due_today, brand, day)
    _, addr = parseaddr(settings.DEFAULT_FROM_EMAIL)
    sender = formataddr((brand.company_name, addr or settings.DEFAULT_FROM_EMAIL)) if brand.company_name else (addr or settings.DEFAULT_FROM_EMAIL)
    msg = EmailMultiAlternatives(subject, body, sender, [to], reply_to=[brand.company_email] if brand.company_email else None)
    try:
        msg.send()
    except Exception as exc:                                                                    # noqa: BLE001 - any mail failure is recorded and retried
        detail = estimates.mail_error_detail(exc)
        log.warning("Task email to %s failed: %s", emp.pk, detail)
        _record(emp, day, "email", "failed", to, len(overdue), len(due_today), manual, detail)
        return "failed"
    _record(emp, day, "email", "sent", to, len(overdue), len(due_today), manual)
    return "sent"


def _send_text(emp, day, overdue, due_today, brand, manual):
    if not emp.task_text:
        return "off"
    number = sms.normalize(emp.phone)
    if not number:
        return "no number"
    if not sms.configured():
        return "not set up"
    if not manual and (_sent_today(emp, day, "text") or _tries_today(emp, day, "text") >= MAX_TRIES):
        return "already"
    try:
        sms.send(number, text_message(emp, len(overdue), len(due_today), brand))
    except sms.SmsError as exc:
        _record(emp, day, "text", "failed", number, len(overdue), len(due_today), manual, str(exc))
        if exc.code == sms.OPTED_OUT_CODE:                                                     # they replied STOP: stop for good
            emp.task_text = False
            emp.save(update_fields=["task_text", "updated_at"])
            return "stopped"
        return "failed"
    _record(emp, day, "text", "sent", number, len(overdue), len(due_today), manual)
    return "sent"


def send_digest(emp, today=None, manual=False, brand=None):
    """Send this person's list now. Returns {'overdue', 'due_today', 'email', 'text'} where each channel says sent / failed / off / already / not set up / ..., or 'nothing due'."""
    today = today or timezone.localdate()
    brand = brand or branding.current()
    overdue, due_today = lists_for(emp, today)
    out = {"overdue": len(overdue), "due_today": len(due_today), "email": "nothing due", "text": "nothing due"}
    if not overdue and not due_today:
        return out
    out["email"] = _send_email(emp, today, overdue, due_today, brand, manual)
    out["text"] = _send_text(emp, today, overdue, due_today, brand, manual)
    return out


def run_auto(now=None):
    """What the hourly job does. Returns {'emails': n, 'texts': n, 'failed': n, 'skipped': n, 'note': text}."""
    now = now or timezone.now()
    brand = branding.current()
    out = {"emails": 0, "texts": 0, "failed": 0, "skipped": 0, "note": ""}
    if not brand.task_reminders_on:
        out["note"] = "Task reminders are turned off (Setup -> Branding)."
        return out
    local = timezone.localtime(now)
    if local.hour < brand.task_reminder_hour:
        out["note"] = f"Too early: task reminders go out from {brand.task_reminder_hour}:00."
        return out
    for emp in Employee.objects.filter(active=True).filter(Q(task_email=True) | Q(task_text=True)).select_related("user"):
        res = send_digest(emp, local.date(), brand=brand)
        for channel, key in (("email", "emails"), ("text", "texts")):
            if res[channel] == "sent":
                out[key] += 1
            elif res[channel] in ("failed", "stopped"):
                out["failed"] += 1
            else:
                out["skipped"] += 1
    return out
