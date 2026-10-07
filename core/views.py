import json
from datetime import date, timedelta
from urllib.parse import urlencode

from django.contrib import admin
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from . import moves
from . import schedule as sched
from .models import Job, ScheduleEntry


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
        "can_edit": request.user.has_perm("core.change_scheduleentry"),
        "move_url": reverse("schedule_move"),
        "undo_url": reverse("schedule_undo"),
        "rain_url": reverse("schedule_rain"),
        "can_rain": request.user.has_perm("core.change_scheduleentry") and request.user.has_perm("core.add_scheduleentry"),
        "today_iso": today.isoformat(),
        "days_choice": days,
        "mode": mode,
        "kinds": ScheduleEntry.Kind.choices,
    }
    return render(request, "core/schedule_board.html", context)


# --------------------------------------------------------------------------
# Drag to reschedule (called by the board's JavaScript)
# --------------------------------------------------------------------------
def _json_body(request):
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        raise moves.MoveError("The request was not understood. Refresh the page and try again.")
    if not isinstance(data, dict):
        raise moves.MoveError("The request was not understood. Refresh the page and try again.")
    return data


def _fail(message, status=400):
    return JsonResponse({"ok": False, "error": message}, status=status)


def schedule_move(request):
    if request.method != "POST":
        return _fail("POST required.", 405)
    if not request.user.has_perm("core.change_scheduleentry"):
        return _fail("You don't have permission to change the schedule.", 403)
    try:
        data = _json_body(request)
        entry = ScheduleEntry.objects.select_related("job", "assigned_crew", "assigned_subcontractor").filter(pk=data.get("entry")).first()
        if not entry:
            raise moves.MoveError("That visit no longer exists. Refresh the page.")
        delta = data.get("delta_days", 0)
        if isinstance(delta, bool) or not isinstance(delta, int):
            raise moves.MoveError("That date is out of range.")
        needs_add = entry.status == ScheduleEntry.Status.RAINED_OUT
        if needs_add and not request.user.has_perm("core.add_scheduleentry"):
            return _fail("Rescheduling a rained-out visit creates a new visit, which you don't have permission to add.", 403)
        result = moves.apply_move(
            entry,
            delta_days=delta,
            lane_key=data.get("lane") or None,
            from_lane_key=data.get("from_lane") or None,
            mode=data.get("mode") or sched.PEOPLE,
        )
    except moves.MoveError as exc:
        return _fail(str(exc))

    model_admin = admin.site._registry[ScheduleEntry]
    if result["created"]:
        model_admin.log_addition(request, result["entry"], f"Created on the schedule board by rescheduling rained-out visit #{entry.pk}.")
    else:
        model_admin.log_change(request, result["entry"], f"Schedule board: {result['summary']}.")
    return JsonResponse({"ok": True, "summary": result["summary"], "warnings": result["warnings"], "undo": result["undo"]})


def schedule_undo(request):
    if request.method != "POST":
        return _fail("POST required.", 405)
    if not request.user.has_perm("core.change_scheduleentry"):
        return _fail("You don't have permission to change the schedule.", 403)
    try:
        entry = moves.restore(_json_body(request))
    except moves.MoveError as exc:
        return _fail(str(exc))
    admin.site._registry[ScheduleEntry].log_change(request, entry, "Schedule board: undid the last move.")
    return JsonResponse({"ok": True})


def schedule_rain(request):
    """Rain out one visit's day or a whole day. With dry_run, only describe what would change."""
    if request.method != "POST":
        return _fail("POST required.", 405)
    if not (request.user.has_perm("core.change_scheduleentry") and request.user.has_perm("core.add_scheduleentry")):
        return _fail("You don't have permission to rain out visits.", 403)
    try:
        data = _json_body(request)
        day = date.fromisoformat(str(data.get("day", "")))
        ids = data.get("entries")
        if ids is not None:
            if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
                raise moves.MoveError("The request was not understood. Refresh the page and try again.")
        affected = moves.rainable_on(day, ids)
        if not affected:
            raise moves.MoveError("Nothing to rain out: no weather-sensitive visits are scheduled that day.")
        if data.get("dry_run"):
            return JsonResponse({
                "ok": True,
                "day": f"{day:%A} {day.month}/{day.day}",
                "visits": [moves.describe_rain(e, day) for e in affected],
            })
        result = moves.rain_out(day, ids)
    except ValueError:
        return _fail("That date was not understood.")
    except moves.MoveError as exc:
        return _fail(str(exc))

    model_admin = admin.site._registry[ScheduleEntry]
    for e in result["changed"]:
        model_admin.log_change(request, e, f"Schedule board: rained out {day.isoformat()}.")
    for e in result["created"]:
        model_admin.log_addition(request, e, f"Created by the schedule board when rain split visit on {day.isoformat()}.")
    return JsonResponse({"ok": True, "summary": result["summary"], "warnings": [], "undo": result["undo"]})


# --------------------------------------------------------------------------
# Sales pipeline board
# --------------------------------------------------------------------------
def pipeline_board(request):
    from . import pipeline as pl

    job_type = request.GET.get("type", "")
    job_type = job_type if job_type in dict(Job.JobType.choices) else ""
    rep = request.GET.get("rep", "")
    rep = rep if rep == "none" or rep.isdigit() else ""
    sort = request.GET.get("sort", "stale")
    sort = sort if sort in pl.SORTS else "stale"
    q = request.GET.get("q", "").strip()[:80]
    show_closed = request.GET.get("closed") == "1"

    board = pl.build_pipeline(job_type=job_type, rep=rep, q=q, sort=sort, show_closed=show_closed)
    context = {
        **admin.site.each_context(request),
        "title": "Pipeline",
        "board": board,
        "job_types": Job.JobType.choices,
        "reps": pl.reps(),
        "sorts": pl.SORTS.items(),
        "f": {"type": job_type, "rep": rep, "sort": sort, "q": q, "closed": show_closed},
        "stale_days": pl.STALE_DAYS,
        "can_edit": request.user.has_perm("core.change_job"),
        "move_url": reverse("pipeline_move"),
        "undo_url": reverse("pipeline_undo"),
        "add_url": reverse("admin:core_job_add"),
        "can_add": request.user.has_perm("core.add_job"),
    }
    return render(request, "core/pipeline_board.html", context)


def pipeline_move(request):
    from . import pipeline as pl

    if request.method != "POST":
        return _fail("POST required.", 405)
    if not request.user.has_perm("core.change_job"):
        return _fail("You don't have permission to move jobs.", 403)
    try:
        data = _json_body(request)
        stage_id = data.get("stage")
        if isinstance(stage_id, bool) or not isinstance(stage_id, int):
            raise moves.MoveError("The request was not understood. Refresh the page and try again.")
        job = Job.objects.select_related("stage", "site").filter(pk=data.get("job")).first()
        if not job:
            raise moves.MoveError("That job no longer exists. Refresh the page.")
        result = pl.move_job(job, stage_id, request.user)
    except (moves.MoveError, pl.PipelineError) as exc:
        return _fail(str(exc))
    admin.site._registry[Job].log_change(
        request, result["job"], f"Pipeline board: moved from {result['from_stage']} to {result['to_stage']}."
    )
    return JsonResponse({"ok": True, "summary": result["summary"], "warnings": result["warnings"], "undo": result["undo"]})


def pipeline_undo(request):
    from . import pipeline as pl

    if request.method != "POST":
        return _fail("POST required.", 405)
    if not request.user.has_perm("core.change_job"):
        return _fail("You don't have permission to move jobs.", 403)
    try:
        job = pl.undo_move(_json_body(request))
    except (moves.MoveError, pl.PipelineError) as exc:
        return _fail(str(exc))
    admin.site._registry[Job].log_change(request, job, "Pipeline board: undid the last move.")
    return JsonResponse({"ok": True})
