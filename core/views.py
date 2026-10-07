from datetime import date, timedelta
from urllib.parse import urlencode

from django.contrib import admin
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from . import schedule as sched
from .models import ScheduleEntry


def _parse_date(value, default):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return default


def schedule_board(request):
    """Lane-style schedule: one lane per person (or crew), days across the top."""
    today = timezone.localdate()
    start = sched.snap_to_monday(_parse_date(request.GET.get("start"), today))
    days = 14 if request.GET.get("days") == "14" else 7
    mode = request.GET.get("mode", sched.PEOPLE)
    mode = mode if mode in (sched.PEOPLE, sched.CREWS) else sched.PEOPLE

    board = sched.build_board(start, days=days, mode=mode)

    def link(**overrides):
        params = {"start": start.isoformat(), "days": days, "mode": mode}
        params.update(overrides)
        return f"{reverse('schedule_board')}?{urlencode(params)}"

    board_qs = urlencode({"from_board": 1, "board_start": start.isoformat(), "board_days": days, "board_mode": mode})
    for lane in board.lanes:
        lane.add_qs = urlencode(lane.add_params)
    for day in board.days:
        day["iso"] = day["date"].isoformat()

    needs_assignment = sum(len(lane.bars) for lane in board.lanes if lane.kind == "attention")
    last_day = board.end
    if start.year == last_day.year and start.month == last_day.month:
        title_range = f"{start:%b} {start.day} - {last_day.day}, {start.year}"
    else:
        title_range = f"{start:%b} {start.day} - {last_day:%b} {last_day.day}, {last_day.year}"

    context = {
        **admin.site.each_context(request),
        "title": "Schedule",
        "board": board,
        "title_range": title_range,
        "add_url": reverse("admin:core_scheduleentry_add"),
        "board_qs": board_qs,
        "needs_assignment": needs_assignment,
        "nav": {
            "prev": link(start=(start - timedelta(days=days)).isoformat()),
            "next": link(start=(start + timedelta(days=days)).isoformat()),
            "today": link(start=today.isoformat()),
            "week1": link(days=7),
            "week2": link(days=14),
            "people": link(mode=sched.PEOPLE),
            "crews": link(mode=sched.CREWS),
        },
        "days_choice": days,
        "mode": mode,
        "kinds": ScheduleEntry.Kind.choices,
    }
    return render(request, "core/schedule_board.html", context)
