"""
r399: which schedule page each person's Schedule menu opens.

Three views: Lanes (the board: everyone's week, a lane per person or crew), Columns (one day, a column per person, hour by hour) and
Week by hour (one person or crew's week, hour by hour). Kept per login on OnboardingProgress. Someone who hasn't picked is asked the
first time they open Schedule; they can change it on Getting started or with the "Make this my default" button on any of the three.
Links that name a view (a job's "see on the schedule", the board's own buttons) still open that view.
"""
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from .models import OnboardingProgress

# key: (name, what it shows, url name)
VIEWS = {
    "board": ("Lanes", "The whole week, one lane per person or crew. Good for seeing who is busy which day.", "schedule_board"),
    "day": ("Columns", "One day, a column per person, hour by hour. Good for booking times.", "schedule_day"),
    "week": ("Week by hour", "One person or crew's week, hour by hour.", "schedule_week_hours"),
}


def choices():
    return [{"key": k, "name": v[0], "text": v[1]} for k, v in VIEWS.items()]


def get(user):
    """The person's view key, or "" if they haven't picked."""
    if not getattr(user, "is_authenticated", False):
        return ""
    return OnboardingProgress.objects.filter(user=user).values_list("schedule_view", flat=True).first() or ""


def put(user, key):
    if key not in VIEWS:
        return False
    row, _ = OnboardingProgress.objects.get_or_create(user=user)
    row.schedule_view = key
    row.save(update_fields=["schedule_view", "updated_at"])
    return True


def url_for(key):
    return reverse(VIEWS.get(key, VIEWS["board"])[2])


def safe_next(request, fallback):
    nxt = request.POST.get("next") or ""
    return nxt if nxt and url_has_allowed_host_and_scheme(nxt, {request.get_host()}, require_https=request.is_secure()) else fallback
