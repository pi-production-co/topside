"""
Automatic estimate follow-ups (Phase B of the growth milestone). Built on core/followups.py (the same email, the same record on the job).

Setup is a card on the Estimate follow-ups page: on/off and up to three emails, each N days after the estimate went out. Rules:
  - off until switched on; only estimates sent on or after the day it was switched on are followed up (old ones are never touched);
  - an email goes only while the estimate still waits for an answer (not accepted, declined, expired, or on a lost job) and the customer has an email address;
  - a reminder staff sent by hand counts as one of the emails, and two are never sent within MIN_GAP_DAYS of each other;
  - only between 8 AM and 6 PM company time, never on Sunday, at most MAX_PER_RUN per hourly run;
  - a failure is skipped and tried again next hour; nothing here ever raises.
Pure data layer (no HTML) so it can be unit-tested.
"""
import logging
from datetime import datetime, time

from django.utils import timezone

from . import estimates, followups
from .models import FollowUpPlan

log = logging.getLogger(__name__)

OPEN_HOUR, CLOSE_HOUR = 8, 18
MAX_PER_RUN = 25


def plan():
    return FollowUpPlan.objects.first() or FollowUpPlan.objects.create()


def steps(p):
    """[days after sent] for the emails that are switched on, in order, ignoring zeros and keeping them increasing."""
    out = []
    for d in (p.first_days, p.second_days, p.third_days):
        if d and (not out or d > out[-1]):
            out.append(d)
    return out


def save_plan(enabled, first, second, third, today=None):
    """Validate and save the card. Returns the plan. Raises ValueError with a message a person can read."""
    def n(text, name, low):
        try:
            v = int(str(text).strip() or 0)
        except ValueError:
            raise ValueError(f"{name} must be a whole number of days.")
        if v and not (low <= v <= 90) or v < 0:
            raise ValueError(f"{name} must be between {low} and 90 days.")
        return v
    a, b, c = n(first, "The first email", 1), n(second, "The second email", 1), n(third, "The third email", 1)
    if not a:
        raise ValueError("The first email needs a number of days.")
    if (b and b <= a) or (c and not b) or (c and c <= b):
        raise ValueError("Each email must come later than the one before it, and the third needs a second.")
    p = plan()
    if enabled and not p.enabled:
        p.enabled_on = today or timezone.localdate()          # estimates already out are left alone
    p.enabled, p.first_days, p.second_days, p.third_days = bool(enabled), a, b, c
    p.save()
    return p


def _open_now(now):
    local = timezone.localtime(now)
    return local.weekday() != 6 and OPEN_HOUR <= local.hour < CLOSE_HOUR


def run_auto(now=None):
    """The hourly job. Returns {'sent','failed','skipped','note'}."""
    now = now or timezone.now()
    out = {"sent": 0, "failed": 0, "skipped": 0, "note": ""}
    p = plan()
    if not p.enabled or not p.enabled_on:
        out["note"] = "Estimate follow-ups are off."
        return out
    if not estimates.email_ready():
        out["note"] = "Email is not set up."
        return out
    if not _open_now(now):
        out["note"] = "Outside sending hours."
        return out
    since = timezone.make_aware(datetime.combine(p.enabled_on, time.min))
    plan_steps = steps(p)
    for row in followups.due(0, now=now, since=since):
        if out["sent"] + out["failed"] >= MAX_PER_RUN:
            out["note"] = "More are waiting; the rest go out next hour."
            break
        n = row["reminders"]
        first_sent_days = row["sent_days"]
        if n >= len(plan_steps) or first_sent_days < plan_steps[n] or row["expired"] or not row["email"]:
            out["skipped"] += 1
            continue
        try:
            followups.send_reminder(row["estimate"], None)
            out["sent"] += 1
        except followups.FollowUpError as exc:
            out["failed"] += 1
            log.info("Auto follow-up skipped for %s: %s", row["number"], exc)
        except Exception:                                    # noqa: BLE001
            out["failed"] += 1
            log.exception("Auto follow-up failed for %s", row["number"])
    return out
