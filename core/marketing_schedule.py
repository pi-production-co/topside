"""Scheduled posts: an approved post is given a day and time, and the hourly job (send_reminders) sends it to Facebook when it is due.

Rules: only approved posts with the homeowner's OK still on the job; the person who scheduled it must still have approval rights; any edit to the
post cancels its schedule (the edit also sends it back for approval); a post that fails is taken off the schedule with the reason saved, never retried
in a loop. No HTML in here, so it can be unit-tested.
"""
from datetime import datetime, time, timedelta

from django.utils import timezone

from . import facebook, marketing
from .models import MarketingPost, MarketingSettings

MAX_AHEAD_DAYS = 90
MAX_PER_RUN = 5


def _aware(day, hour):
    return timezone.make_aware(datetime.combine(day, time(hour=hour)), timezone.get_current_timezone())


def next_slot(now=None):
    """The next day (from today) at the usual hour with no post already scheduled, skipping weekends when asked."""
    now = now or timezone.now()
    ms = MarketingSettings.current()
    taken = {timezone.localtime(p.scheduled_for).date() for p in MarketingPost.objects.filter(scheduled_for__isnull=False)}
    day = timezone.localdate(now)
    for _ in range(MAX_AHEAD_DAYS):
        slot = _aware(day, ms.post_hour)
        if slot > now and day not in taken and not (ms.weekdays_only and day.weekday() >= 5):
            return slot
        day += timedelta(days=1)
    raise marketing.MarketingError("No open day in the next 90 days.")


NETWORK_KEYS = ("facebook", "instagram")


def clean_networks(nets):
    out = [n for n in (nets or ["facebook"]) if n in NETWORK_KEYS]
    return list(dict.fromkeys(out)) or ["facebook"]


def schedule(post, user, when=None, now=None, networks=None):
    now = now or timezone.now()
    if not marketing.can_approve(user):
        raise marketing.MarketingError("Only the marketing director can schedule posts.")
    if post.status != MarketingPost.Status.APPROVED:
        raise marketing.MarketingError("Only an approved post can be scheduled.")
    nets = clean_networks(networks)
    marketing.require_ok(post.job)
    if not facebook.connected():
        raise marketing.MarketingError("No Facebook Page is connected. Connect one in Marketing settings.")
    for n in nets:
        if getattr(post, f"{n}_post_id"):
            raise marketing.MarketingError(f"This post is already on {n.capitalize()}.")
        if not getattr(post, f"caption_{n}").strip():
            raise marketing.MarketingError(f"This post has no {n.capitalize()} caption.")
    if "instagram" in nets and not facebook.instagram_ready():
        raise marketing.MarketingError("No Instagram account is linked to the Facebook Page.")
    when = when or next_slot(now)
    if when <= now:
        raise marketing.MarketingError("Pick a time in the future.")
    if when > now + timedelta(days=MAX_AHEAD_DAYS):
        raise marketing.MarketingError("Pick a time within the next 90 days.")
    post.scheduled_for, post.scheduled_by, post.schedule_networks = when, user, ",".join(nets)
    post.save(update_fields=["scheduled_for", "scheduled_by", "schedule_networks", "updated_at"])
    return when


def unschedule(post):
    post.scheduled_for = post.scheduled_by = None
    post.save(update_fields=["scheduled_for", "scheduled_by", "updated_at"])


def queue():
    return list(MarketingPost.objects.filter(scheduled_for__isnull=False).select_related("job", "job__site", "job__primary_contact").order_by("scheduled_for"))


def post_to(post, user, net, scheduled=False):
    """Send to one network. Returns the network's post id."""
    if net == "instagram":
        return facebook.publish_instagram(post, user, scheduled=scheduled)
    return facebook.publish(post, user, scheduled=scheduled)


def run_due(now=None):
    """Send every due post to the networks chosen for it (up to a few posts per run). Returns {'posted': n, 'failed': n}, counted per network."""
    now = now or timezone.now()
    out = {"posted": 0, "failed": 0}
    due = MarketingPost.objects.filter(scheduled_for__lte=now).select_related("job", "scheduled_by").order_by("scheduled_for")[:MAX_PER_RUN]
    for post in due:
        for net in clean_networks((post.schedule_networks or "facebook").split(",")):
            if getattr(post, f"{net}_post_id"):
                continue
            try:
                post_to(post, post.scheduled_by, net, scheduled=True)
                out["posted"] += 1
            except Exception as exc:                   # one bad post or network must not stop the others
                setattr(post, f"{net}_error", ("Scheduled post failed: " + str(exc))[:300])
                out["failed"] += 1
        post.scheduled_for, post.scheduled_by = None, None
        post.save(update_fields=["scheduled_for", "scheduled_by", "facebook_error", "instagram_error", "updated_at"])
    return out
