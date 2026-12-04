"""The larger everyday pages: schedule board and visit list, pipeline board, customer page, dashboard, My day, Field mode and the app icon and manifest.
"""
import json
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from django.contrib import admin
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.utils.safestring import mark_safe
from django.urls import reverse
from django.utils import timezone

from . import credits, weather_plan, profit, roles, saved_filters, attention, backup, corrections, branding, day_sheet as daysheet, invoices, receivables, reminders, sms, dashboard as dash, directory, logs, moves, geofence, myday, visit_list, weather
from . import oncall, schedule as sched
from .models import Employee, Invoice, Job, ScheduleEntry, TimeEntry


def _parse_date(value, default):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return default


def _lane_picker(board, user):
    """The 'who to show' list: groups of lanes with a tick for each shown one, plus a 'just me' shortcut."""
    shown = set(board.shown)
    groups = []
    for key, label, group in board.choices:
        if not groups or groups[-1]["name"] != group:
            groups.append({"name": group, "lanes": []})
        groups[-1]["lanes"].append({"key": key, "label": label, "on": key in shown or not shown})
    me = ""
    emp = Employee.objects.filter(user=user).first() if getattr(user, "pk", None) else None
    if emp and board.mode == sched.PEOPLE and any(c[0] == f"emp:{emp.pk}" for c in board.choices):
        me = f"emp:{emp.pk}"
    total = len(board.choices)
    return {"groups": groups, "me": me, "total": total, "picked": len(shown) if shown else total, "filtered": bool(shown)}


def schedule_board(request):
    """Lane-style schedule: one lane per person (or crew), days across the top."""
    if not _may(request.user, "scheduleentry"):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    today = timezone.localdate()
    start = sched.snap_to_monday(_parse_date(request.GET.get("start"), today))
    days = 14 if request.GET.get("days") == "14" else 7
    mode = request.GET.get("mode", sched.PEOPLE)
    mode = mode if mode in (sched.PEOPLE, sched.CREWS) else sched.PEOPLE

    only = {k for k in request.GET.getlist("lane") if k}
    board = sched.build_board(start, days=days, mode=mode, only=only)
    lane_pairs = [("lane", k) for k in board.shown]

    def link(keep_lanes=True, **overrides):
        params = {"start": start.isoformat(), "days": days, "mode": mode}
        params.update(overrides)
        pairs = list(params.items()) + (lane_pairs if keep_lanes else [])
        return f"{reverse('schedule_board')}?{urlencode(pairs)}"

    board_qs = urlencode([("from_board", 1), ("board_start", start.isoformat()), ("board_days", days), ("board_mode", mode)] + [("board_lane", k) for k in board.shown])
    for lane in board.lanes:
        lane.add_qs = urlencode(lane.add_params)
    wx = weather.risky_days()
    for day in board.days:
        day["iso"] = day["date"].isoformat()
        day["weather"] = wx.get(day["date"], {}).get("text", "")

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
            "people": link(keep_lanes=False, mode=sched.PEOPLE),
            "crews": link(keep_lanes=False, mode=sched.CREWS),
            "everyone": link(keep_lanes=False, everyone=1),
        },
        "can_edit": request.user.has_perm("core.change_scheduleentry"),
        "can_add": request.user.has_perm("core.add_scheduleentry"),         # r388: the "+ Add visit" button
        "move_url": reverse("schedule_move"),
        "undo_url": reverse("schedule_undo"),
        "rain_url": reverse("schedule_rain"),
        "detail_url": reverse("schedule_entry_detail", args=[0]),
        "log_cfg": log_cfg_for(request.user),
        "status_url": reverse("schedule_status"),
        "item_url": reverse("visit_item"),
        "can_rain": request.user.has_perm("core.change_scheduleentry") and request.user.has_perm("core.add_scheduleentry"),
        "today_iso": today.isoformat(),
        "days_choice": days,
        "mode": mode,
        "kinds": ScheduleEntry.Kind.choices,
        "picker": _lane_picker(board, request.user),
        "oncall": [dict(w, words=oncall.words(w)) for w in oncall.for_days([d["date"] for d in board.days])],
        "oncall_url": reverse("on_call"),
    }
    context["sched_default"] = _sched_default(request, "board")
    return render(request, "core/schedule_board.html", context)


def schedule_week_hours(request):
    """One week by the hour for one person or crew (tick up to three to compare). See core/week_hours.py."""
    if not _may(request.user, "scheduleentry"):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    from . import week_hours
    today = timezone.localdate()
    start = sched.snap_to_monday(_parse_date(request.GET.get("date"), today))
    mode = request.GET.get("mode", sched.PEOPLE)
    mode = mode if mode in (sched.PEOPLE, sched.CREWS) else sched.PEOPLE
    w = week_hours.build(start, mode, [k for k in request.GET.getlist("lane") if k], request.user)
    lane_pairs = [("lane", k) for k in w["picked"]]

    def link(keep_lanes=True, **kw):
        params = {"date": start.isoformat(), "mode": mode}
        params.update(kw)
        return f"{reverse('schedule_week_hours')}?{urlencode(list(params.items()) + (lane_pairs if keep_lanes else []))}"

    groups = []
    for key, label, group in w["choices"]:
        if not groups or groups[-1]["name"] != group:
            groups.append({"name": group, "lanes": []})
        groups[-1]["lanes"].append({"key": key, "label": label, "on": key in w["picked"]})
    for day in w["days"]:
        for col in day["cols"]:
            lane = next(x for x in w["lanes"] if x.key == col["key"])
            col["add_qs"] = urlencode(lane.add_params)
            for b in col["blocks"]:
                b["url"] = reverse("admin:core_scheduleentry_change", args=[b["entry"].pk])
    end = start + timedelta(days=6)
    context = {
        **admin.site.each_context(request),
        "title": "Schedule week by the hour",
        "w": w, "mode": mode, "ncols": max(len(w["picked"]), 1), "groups": groups, "max_lanes": week_hours.MAX_LANES,
        "range_label": f"{start:%b} {start.day} - {end:%b} {end.day}, {end.year}" if start.month != end.month else f"{start:%b} {start.day} - {end.day}, {end.year}",
        "add_url": reverse("admin:core_scheduleentry_add"),
        "board_qs": urlencode([("from_board", 1), ("board_start", start.isoformat()), ("board_days", 7), ("board_mode", mode)] + [("board_lane", k) for k in w["picked"]]),
        "detail_url": reverse("schedule_entry_detail", args=[0]), "status_url": reverse("schedule_status"), "item_url": reverse("visit_item"), "log_cfg": log_cfg_for(request.user),
        "nav": {
            "prev": link(date=(start - timedelta(days=7)).isoformat()), "next": link(date=(start + timedelta(days=7)).isoformat()), "today": link(date=today.isoformat()),
            "people": link(False, mode=sched.PEOPLE), "crews": link(False, mode=sched.CREWS),
            "day": f"{reverse('schedule_day')}?{urlencode([('date', today.isoformat() if start <= today <= end else start.isoformat()), ('mode', mode)])}",
            "week": f"{reverse('schedule_board')}?{urlencode([('start', start.isoformat()), ('mode', mode)])}",
        },
    }
    context["sched_default"] = _sched_default(request, "week")
    return render(request, "core/schedule_week_hours.html", context)


def schedule_day(request):
    """One day by the hour: a column per person or crew, hours down the side. Read-only; click a block to open the visit."""
    if not _may(request.user, "scheduleentry"):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    today = timezone.localdate()
    day = _parse_date(request.GET.get("date"), today)
    mode = request.GET.get("mode", sched.PEOPLE)
    mode = mode if mode in (sched.PEOPLE, sched.CREWS) else sched.PEOPLE
    only = {k for k in request.GET.getlist("lane") if k}
    board = sched.build_board(day, days=7, mode=mode, only=only)
    lane_pairs = [("lane", k) for k in board.shown]
    tz = timezone.get_current_timezone()
    d0 = timezone.make_aware(datetime.combine(day, time.min), tz)
    d1 = d0 + timedelta(days=1)
    lo, hi = 6, 20
    columns = []
    for lane in board.lanes:
        col = {"label": lane.label, "sublabel": lane.sublabel, "kind": lane.kind, "blocks": [], "add_qs": urlencode(lane.add_params)}
        for bar in lane.bars:
            e = bar.entry
            if not (e.starts_at < d1 and e.ends_at > d0):
                continue
            s_loc = max(timezone.localtime(e.starts_at), timezone.localtime(d0))
            e_loc = min(timezone.localtime(e.ends_at), timezone.localtime(d1))
            s_min = s_loc.hour * 60 + s_loc.minute
            e_min = 24 * 60 if e_loc >= timezone.localtime(d1) else e_loc.hour * 60 + e_loc.minute
            lo, hi = min(lo, s_min // 60), max(hi, -(-e_min // 60))
            col["blocks"].append({"bar": bar, "s": s_min, "e": max(e_min, s_min + 20)})
        if col["blocks"] or lane.kind in ("person", "crew"):   # people and crews always get a column so an empty one can be clicked to book
            columns.append(col)
    hi = min(hi, 24)
    span = (hi - lo) * 60
    for col in columns:
        for b in col["blocks"]:
            b["top"] = round((b["s"] - lo * 60) * 100 / span, 3)
            b["height"] = round((min(b["e"], hi * 60) - b["s"]) * 100 / span, 3)
            b["url"] = reverse("admin:core_scheduleentry_change", args=[b["bar"].entry.pk])
    hours = [{"label": (datetime(2000, 1, 1, h % 24).strftime("%I %p").lstrip("0").lower()), "top": round((h - lo) * 100 / (hi - lo), 3)} for h in range(lo, hi)]

    def link(keep_lanes=True, **kw):
        params = {"date": day.isoformat(), "mode": mode}
        params.update(kw)
        return f"{reverse('schedule_day')}?{urlencode(list(params.items()) + (lane_pairs if keep_lanes else []))}"

    context = {
        **admin.site.each_context(request),
        "title": "Schedule by the hour",
        "day": day, "is_today": day == today, "columns": columns, "hours": hours, "mode": mode,
        "rows_px": (hi - lo) * 48, "hour_count": hi - lo, "first_hour": lo,
        "add_url": reverse("admin:core_scheduleentry_add"),
        "board_qs": urlencode([("from_board", 1), ("board_start", sched.snap_to_monday(day).isoformat()), ("board_days", 7), ("board_mode", mode)] + [("board_lane", k) for k in board.shown]),
        "has_blocks": any(c["blocks"] for c in columns),
        "picker": _lane_picker(board, request.user),
        "board_lanes": board.shown,
        "detail_url": reverse("schedule_entry_detail", args=[0]), "status_url": reverse("schedule_status"), "item_url": reverse("visit_item"), "log_cfg": log_cfg_for(request.user),
        "nav": {
            "prev": link(date=(day - timedelta(days=1)).isoformat()),
            "next": link(date=(day + timedelta(days=1)).isoformat()),
            "today": link(date=today.isoformat()),
            "people": link(False, mode=sched.PEOPLE), "crews": link(False, mode=sched.CREWS),
            "everyone": link(False, everyone=1),
            "week": f"{reverse('schedule_board')}?{urlencode([('start', day.isoformat()), ('mode', mode)] + lane_pairs)}",
            "week_hours": f"{reverse('schedule_week_hours')}?{urlencode([('date', day.isoformat()), ('mode', mode)] + lane_pairs)}",
        },
    }
    context["sched_default"] = _sched_default(request, "day")
    return render(request, "core/schedule_day.html", context)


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

    if not _may(request.user, "job"):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied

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
        "detail_url": reverse("pipeline_job_detail", args=[0]),
        "log_cfg": log_cfg_for(request.user),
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
        seen = data.get("from")                         # r367: the stage the board showed the card in (optional)
        result = pl.move_job(job, stage_id, request.user, from_stage_id=seen if isinstance(seen, int) and not isinstance(seen, bool) else None)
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


def schedule_entry_detail(request, pk):
    """Everything the board's side panel shows for one visit."""
    if not (request.user.has_perm("core.view_scheduleentry") or request.user.has_perm("core.change_scheduleentry")):
        return _fail("You don't have permission to view the schedule.", 403)
    entry = (
        ScheduleEntry.objects.select_related("job__site", "job__primary_contact", "job__stage", "job__sales_rep", "assigned_crew__lead", "assigned_subcontractor")
        .prefetch_related("employees", "assigned_crew__members")
        .filter(pk=pk).first()
    )
    if not entry:
        return _fail("That visit no longer exists. Refresh the page.", 404)
    job, site, contact = entry.job, entry.job.site, entry.job.primary_contact
    start, end = timezone.localtime(entry.starts_at), timezone.localtime(entry.ends_at)
    fmt = lambda d: d.strftime("%I:%M %p").lstrip("0")  # noqa: E731  (no %-I: Windows)
    day = lambda d: f"{d:%A}, {d:%B} {d.day}"  # noqa: E731
    when = f"{day(start)}, {fmt(start)} - {fmt(end)}" if start.date() == end.date() else f"{day(start)} {fmt(start)} to {day(end)} {fmt(end)}"
    crew = entry.assigned_crew
    people = [p.name for p in entry.employees.all()]
    crew_members = []
    if crew and not people:
        crew_members = [m.name for m in sorted(crew.members.all(), key=lambda m: m.name.lower())]   # r369: a fixed order (PostgreSQL has none)
        if crew.lead_id and crew.lead.name not in crew_members:
            crew_members.insert(0, crew.lead.name)
    address = ", ".join(x for x in [site.address, site.city, f"{site.state} {site.zip_code}".strip()] if x)
    can_edit = request.user.has_perm("core.change_scheduleentry")
    qs = request.GET.get("qs", "")
    from .schedule import RAINABLE_STATUSES, WEATHER_KINDS
    return JsonResponse({
        "ok": True,
        "id": entry.pk,
        "kind": entry.get_kind_display(),
        "kind_key": entry.kind,
        "status": entry.get_status_display(),
        "status_key": entry.status,
        "when": when,
        "job_number": job.job_number,
        "job_type": job.get_job_type_display(),
        "stage": job.stage.label,
        "client": contact.name,
        "phone": contact.phone,
        "address": address,
        "site_notes": site.notes,
        "heads_up": job.heads_up,
        "rep": job.sales_rep.name if job.sales_rep_id else "",
        "crew": crew.name if crew else "",
        "crew_members": crew_members,
        "sub": entry.assigned_subcontractor.company if entry.assigned_subcontractor_id else "",
        "people": people,
        "notes": entry.notes,
        "rescheduled_from": entry.rescheduled_from_id,
        "items": [{"id": i.pk, "text": i.text, "done": i.done} for i in entry.work_items.all()],
        "can_tick": request.user.has_perm("core.change_visitline"),
        "edit_url": reverse("admin:core_scheduleentry_change", args=[entry.pk]) + (f"?{qs}" if qs else ""),
        "job_url": reverse("admin:core_job_change", args=[job.pk]),
        "customer_url": reverse("customer_page", args=[contact.pk]),
        "job_id": job.pk,
        "contact_id": contact.pk,
        "log": logs.job_log(job, 4),
        "can_edit": can_edit,
        "actions": moves.status_actions(entry) if can_edit else [],
        "rainable": can_edit and request.user.has_perm("core.add_scheduleentry") and entry.kind in WEATHER_KINDS and entry.status in RAINABLE_STATUSES,
    })


def _status_json(job, today):
    from . import job_status

    x = job_status.bulk([job.pk], today)[job.pk]
    hold = x["hold"]
    if hold:
        hold = {"text": hold["text"], "days": hold["days"], "expected_on": f"{hold['expected_on']:%b} {hold['expected_on'].day}" if hold["expected_on"] else ""}
    return {"hold": hold, "tasks_total": x["tasks_total"], "tasks_done": x["tasks_done"], "late_tasks": x["late_tasks"]}


def pipeline_job_detail(request, pk):
    """Everything the pipeline board's side panel shows for one job."""
    from . import pipeline as pl
    from .models import StageDefinition

    if not (request.user.has_perm("core.view_job") or request.user.has_perm("core.change_job")):
        return _fail("You don't have permission to view jobs.", 403)
    job = (
        Job.objects.select_related("site", "primary_contact", "stage", "sales_rep", "project_manager")
        .filter(pk=pk).first()
    )
    if not job:
        return _fail("That job no longer exists. Refresh the page.", 404)
    today = timezone.localdate()
    contact, site = job.primary_contact, job.site
    address = ", ".join(x for x in [site.address, site.city, f"{site.state} {site.zip_code}".strip()] if x)
    last_move = job.stage_history.filter(to_stage=job.stage).order_by("-changed_at").first()
    since = last_move.changed_at if last_move else job.created_at
    history = [
        {"from": h.from_stage.label if h.from_stage_id else "", "to": h.to_stage.label, "on": f"{timezone.localtime(h.changed_at):%b} {timezone.localtime(h.changed_at).day}"}
        for h in job.stage_history.select_related("from_stage", "to_stage").order_by("-changed_at")[:5]
    ]
    fmt = lambda d: d.strftime("%I:%M %p").lstrip("0")  # noqa: E731  (no %-I: Windows)
    visits = []
    for v in job.schedule_entries.exclude(status__in=["cancelled", "rained_out", "done"]).filter(ends_at__gte=timezone.now()).order_by("starts_at")[:4]:
        s0 = timezone.localtime(v.starts_at)
        visits.append(f"{v.get_kind_display()}: {s0:%a} {s0.month}/{s0.day}, {fmt(s0)}")
    notes = [n.body for n in job.notes.all()[:3]]
    claim = getattr(job, "claim", None) if hasattr(job, "claim") else None
    stages = [{"id": st.pk, "label": st.label} for st in StageDefinition.objects.all() if pl.stage_applies(st, job)]
    return JsonResponse({
        "ok": True,
        "id": job.pk,
        "job_number": job.job_number,
        "client": contact.name,
        "phone": contact.phone,
        "email": contact.email,
        "address": address,
        "site_notes": site.notes,
        "heads_up": job.heads_up,
        "job_type": job.get_job_type_display(),
        "type_key": job.job_type,
        "stage": job.stage.label,
        "stage_id": job.stage_id,
        "stages": stages,
        "days_in_stage": max((today - timezone.localtime(since).date()).days, 0),
        **_status_json(job, today),
        "rep": job.sales_rep.name if job.sales_rep_id else "",
        "pm": job.project_manager.name if job.project_manager_id else "",
        "lead_source": job.lead_source,
        "value": pl.whole_dollars(job.contract_total_cents) if job.contract_total_cents else "",
        "sold_at": f"{job.sold_at:%b} {job.sold_at.day}, {job.sold_at.year}" if job.sold_at else "",
        "claim": ({"carrier": claim.carrier, "number": claim.claim_number, "status": claim.get_status_display(), "adjuster": claim.adjuster_name} if claim else None),
        "history": history,
        "visits": visits,
        "notes": notes,
        "job_url": reverse("admin:core_job_change", args=[job.pk]),
        "customer_url": reverse("customer_page", args=[contact.pk]),
        "job_id": job.pk,
        "contact_id": contact.pk,
        "log": logs.job_log(job, 4),
        "can_edit": request.user.has_perm("core.change_job"),
    })


def schedule_status(request):
    """Quick status change from the visit panel (Confirm, Start, Mark done, Cancel, Restore)."""
    if request.method != "POST":
        return _fail("POST required.", 405)
    if not request.user.has_perm("core.change_scheduleentry"):
        return _fail("You don't have permission to change the schedule.", 403)
    try:
        data = _json_body(request)
        entry = ScheduleEntry.objects.select_related("job").filter(pk=data.get("entry")).first()
        if not entry:
            raise moves.MoveError("That visit no longer exists. Refresh the page.")
        new_status = data.get("status")
        if not isinstance(new_status, str):
            raise moves.MoveError("The request was not understood. Refresh the page and try again.")
        result = moves.set_status(entry, new_status)
    except moves.MoveError as exc:
        return _fail(str(exc))
    admin.site._registry[ScheduleEntry].log_change(request, result["entry"], f"Schedule board: {result['summary']}.")
    return JsonResponse({"ok": True, "summary": result["summary"], "warnings": result["warnings"], "undo": result["undo"]})


# --------------------------------------------------------------------------
# Logging notes and calls
# --------------------------------------------------------------------------
def log_types_for(user):
    """The entry types this person may add (notes and calls have separate permissions)."""
    can_note, can_comm = user.has_perm("core.add_note"), user.has_perm("core.add_communication")
    return [(v, label) for v, label in logs.ENTRY_TYPES if (can_note if v == "note" else can_comm)]


def log_cfg_for(user):
    """Settings the shared log form needs on the page (rendered with json_script)."""
    from . import voice
    return {"types": log_types_for(user), "url": reverse("log_add"), "undo": reverse("log_undo"),
            "voice": voice.cfg(reverse("voice_transcribe")), "uid": user.pk, "mentions": reverse("mention_names")}


def log_add(request):
    if request.method != "POST":
        return _fail("POST required.", 405)
    try:
        data = _json_body(request)
        entry_type = data.get("type")
        allowed = {v for v, _ in log_types_for(request.user)}
        if entry_type in {v for v, _ in logs.ENTRY_TYPES} and entry_type not in allowed:
            return _fail("You don't have permission to add that.", 403)
        result = logs.add_entry(request.user, entry_type, data.get("body"), data.get("job"), data.get("contact"))
    except (moves.MoveError, logs.LogError) as exc:
        return _fail(str(exc))
    from .models import Communication, Note
    model = Note if result["kind"] == "note" else Communication
    admin.site._registry[model].log_addition(request, result["obj"], [{"added": {}}])
    return JsonResponse({
        "ok": True, "summary": result["summary"],
        "undo": {"kind": result["kind"], "id": result["id"]},
    })


def log_undo(request):
    if request.method != "POST":
        return _fail("POST required.", 405)
    try:
        data = _json_body(request)
        perm = {"note": "core.delete_note", "comm": "core.delete_communication"}.get(data.get("kind"))
        # undoing your own just-added entry needs the add permission, not delete
        perm = perm and perm.replace("delete_", "add_")
        if perm and not request.user.has_perm(perm):
            return _fail("You don't have permission to do that.", 403)
        logs.undo_entry(data.get("kind"), data.get("id"))
    except (moves.MoveError, logs.LogError) as exc:
        return _fail(str(exc))
    return JsonResponse({"ok": True})


# --------------------------------------------------------------------------
# Customer page
# --------------------------------------------------------------------------
def _customer_invoice_url(contact, jobs):
    """Where this customer's "Add an invoice" button goes: straight to the New invoice page when they have one job,
    otherwise to the find-the-job page already searched for their name. Empty when they have no job yet."""
    jobs = list(jobs)
    if not jobs:
        return ""
    if len(jobs) == 1:
        return reverse("invoice_new", args=[jobs[0].pk])
    return f"{reverse('invoice_pick_job')}?{urlencode({'q': contact.name})}"


def _customer_visit_url(contact, jobs, user):
    """Where this customer's "Schedule a visit" button goes: the visit form for their one job, or the find-the-job page when they have several.
    Empty when they have no job yet or the person may not add visits."""
    jobs = list(jobs)
    if not jobs or not user.has_perm("core.add_scheduleentry"):
        return ""
    if len(jobs) == 1:
        return f"{reverse('admin:core_scheduleentry_add')}?job={jobs[0].pk}"
    return f"{reverse('visit_pick_job')}?{urlencode({'q': contact.name})}"


def _customer_estimate_url(contact, jobs, user):
    """Customer page > "Create estimate": the estimate form for their one job (next version number), or the find-the-job page when they have several.
    With no job yet it opens the new-job form (then=estimate) and saving the job carries on to the estimate form. Empty when the person may not add estimates.
    The multiple-job case scopes the picker to this customer's id (not a name search), so a same-named customer's jobs never show up there."""
    jobs = list(jobs)
    if not user.has_perm("core.add_estimate"):
        return ""
    if not jobs:           # brand new customer: start the job (their name filled in); saving it carries on to the estimate form
        if not user.has_perm("core.add_job"):
            return ""
        return f"{reverse('admin:core_job_add')}?{urlencode({'primary_contact': contact.pk, 'then': 'estimate'})}"
    if len(jobs) == 1:
        last = jobs[0].estimates.order_by("-version").values_list("version", flat=True).first() or 0
        return f"{reverse('admin:core_estimate_add')}?job={jobs[0].pk}&version={last + 1}"
    return f"{reverse('estimate_pick_job')}?{urlencode({'customer': contact.pk})}"


def _availability_card(user, contact=None, job=None, jobs=()):
    """The open-days strip for the customer / job page; None when the person may not see the schedule."""
    from . import availability as av
    if not (user.has_perm("core.view_scheduleentry") or user.has_perm("core.change_scheduleentry")):
        return None
    jobs = list(jobs)
    card = av.build(job=job, jobs=jobs)
    can_add = user.has_perm("core.add_scheduleentry")
    add_url = reverse("admin:core_scheduleentry_add")
    if job is not None:
        return av.tile_urls(card, job=job, add_url=add_url if can_add else "")
    if len(jobs) == 1:
        return av.tile_urls(card, job=jobs[0], add_url=add_url if can_add else "")
    return av.tile_urls(card, contact=contact, pick_url=reverse("visit_pick_job") if can_add and jobs else "")


def _initials(name):
    """v2 (r386): up to two letters for the customer page's round badge: "Pat Hayes" -> "PH", "Hayes Roofing LLC" -> "HR", "" -> "?"."""
    words = [w for w in (name or "").replace("&", " ").split() if w[:1].isalnum()]
    return "".join(w[0] for w in words[:2]).upper() or "?"


def customer_page(request, pk):
    from django.http import Http404
    from . import customer_moves as cm
    from . import customers as cu
    from .models import Contact

    if not (request.user.has_perm("core.view_contact") or request.user.has_perm("core.change_contact")):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    contact = Contact.objects.filter(pk=pk).first()
    if not contact:
        raise Http404("That customer doesn't exist.")
    data = cu.build_customer(contact)
    for row in data["jobs"]:
        row.money = cu.money(row.contract_total_cents)
    for row in data["invoice_rows"]:
        row["total_fmt"], row["paid_fmt"], row["balance_fmt"] = cu.money(row["total"]), cu.money(row["paid"]), cu.money(row["balance"])
        row["print_url"] = reverse("invoice_print", args=[row["inv"].pk])
    from . import customer_glance
    context = {
        "glance": customer_glance.summary(data, request.user),
        "attention": customer_glance.attention(data, request.user, can_see_invoices=_may_invoices(request.user)),
        "can_see_invoices": _may_invoices(request.user),
        "closed_keys": sorted(cu.CLOSED_STAGE_KEYS),
        **admin.site.each_context(request),
        "title": contact.name,
        "initials": _initials(contact.name),
        **data,
        "tiles_fmt": {k: (cu.money(v) if k in ("sold", "invoiced", "collected", "balance") else v) for k, v in data["tiles"].items()},
        "edit_url": reverse("admin:core_contact_change", args=[contact.pk]),
        "people": list(contact.people.all()),
        "add_job_url": reverse("admin:core_job_add"),
        "can_edit": request.user.has_perm("core.change_contact"),
        "can_move": request.user.has_perm("core.change_contact") and request.user.has_perm("core.change_prospect") and request.user.has_perm("core.add_prospect") and not cm.blocker(contact),
        "prospect": cm.prospect_for(contact),
        "can_add_job": request.user.has_perm("core.add_job"),
        "can_add_invoice": request.user.has_perm("core.add_invoice"),
        "signup_url": request.build_absolute_uri(reverse("texts_signup")),
        "new_invoice_url": _customer_invoice_url(contact, data["jobs"]),
        "schedule_url": _customer_visit_url(contact, data["jobs"], request.user),
        "avail": _availability_card(request.user, contact=contact, jobs=data["jobs"]),
        "new_estimate_url": _customer_estimate_url(contact, data["jobs"], request.user),
        "log_cfg": log_cfg_for(request.user),
        "log_jobs": [(j.pk, f"{j.job_number} - {j.site.address}") for j in data["jobs"]],
    }
    return render(request, "core/customer_page.html", context)


# --------------------------------------------------------------------------
# Customer directory (customers -> jobs -> upcoming visits)
# --------------------------------------------------------------------------
def customer_directory(request):
    from django.core.exceptions import PermissionDenied

    if not (request.user.has_perm("core.view_contact") or request.user.has_perm("core.change_contact")):
        raise PermissionDenied
    q = request.GET.get("q", "").strip()[:100]
    try:
        page = int(request.GET.get("page", 1))
    except ValueError:
        page = 1
    d = directory.build_directory(
        q=q, sort=request.GET.get("sort", "recent"), open_only=request.GET.get("open") == "1",
        upcoming_only=request.GET.get("upcoming") == "1", page=page,
    )
    def link(**over):
        params = {"q": d.q, "sort": d.sort, "open": "1" if d.open_only else "", "upcoming": "1" if d.upcoming_only else "", "page": d.page}
        params.update(over)
        return f"{reverse('customer_directory')}?{urlencode({k: v for k, v in params.items() if v not in ('', None)})}"
    for c in d.customers:
        c.url = reverse("customer_page", args=[c.id])
        for j in c.jobs:
            j.url = reverse("admin:core_job_change", args=[j.id])
            j.money = f"{j.value_cents // 100:,}" if j.value_cents else ""
            for v in j.visits:
                v.url = f"{reverse('schedule_board')}?{urlencode({'start': v.day})}"
    context = {
        **admin.site.each_context(request),
        "title": "Customers",
        "d": d,
        "sorts": directory.SORTS,
        "prev_url": link(page=d.page - 1) if d.page > 1 else "",
        "next_url": link(page=d.page + 1) if d.page < d.pages else "",
        "can_add": request.user.has_perm("core.add_contact"),
        "add_url": reverse("admin:core_contact_add"),
        "names_url": reverse("business_names") if request.user.has_perm("core.change_contact") else "",
    }
    return render(request, "core/customer_directory.html", context)


# --------------------------------------------------------------------------
# Visit list (customers -> jobs -> visits)
# --------------------------------------------------------------------------
def visit_list_page(request):
    if not (request.user.has_perm("core.view_scheduleentry") or request.user.has_perm("core.change_scheduleentry")):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    g = request.GET
    try:
        page = int(g.get("page", 1))
    except ValueError:
        page = 1
    v = visit_list.build_visit_list(
        q=g.get("q", "").strip()[:100], sort=g.get("sort", "soonest"), when=g.get("when", "upcoming"),
        status=g.get("status", "active"), kind=g.get("kind", ""), needs_assignment=g.get("unassigned") == "1", page=page,
    )

    def link(**over):
        params = {"q": v.q, "sort": v.sort, "when": v.when, "status": v.status, "kind": v.kind,
                  "unassigned": "1" if v.needs_assignment else "", "page": v.page}
        params.update(over)
        return f"{reverse('visit_list')}?{urlencode({k: x for k, x in params.items() if x not in ('', None)})}"

    can_edit = request.user.has_perm("core.change_scheduleentry")
    for c in v.customers:
        c.url = reverse("customer_page", args=[c.id])
        for j in c.jobs:
            j.url = reverse("admin:core_job_change", args=[j.id])
            for item in j.visits:
                item.board_url = f"{reverse('schedule_board')}?{urlencode({'start': item.day})}"
                item.edit_url = reverse("admin:core_scheduleentry_change", args=[item.id])
    context = {
        **admin.site.each_context(request),
        "title": "Visit list",
        "v": v,
        "sorts": visit_list.SORTS, "whens": visit_list.WHENS, "statuses": visit_list.STATUS_FILTERS,
        "kinds": ScheduleEntry.Kind.choices,
        "prev_url": link(page=v.page - 1) if v.page > 1 else "",
        "next_url": link(page=v.page + 1) if v.page < v.pages else "",
        "can_add": request.user.has_perm("core.add_scheduleentry"),
        "can_edit": can_edit,
        "add_url": reverse("admin:core_scheduleentry_add"),
        "table_url": reverse("admin:core_scheduleentry_changelist"),
        "status_url": reverse("schedule_status"),
        "undo_url": reverse("schedule_undo"),
        "rain_url": reverse("schedule_rain"),
        "detail_url": reverse("schedule_entry_detail", args=[0]),
        "can_rain": can_edit and request.user.has_perm("core.add_scheduleentry"),   # same rule as the rain endpoint
    }
    return render(request, "core/visit_list.html", context)


def brand_favicon(request):
    """The stock favicon, drawn in the current brand color (public: browsers fetch it before sign-in)."""
    from django.http import HttpResponse

    from . import branding

    color = branding.current(request).primary_color or branding.STOCK_COLOR
    response = HttpResponse(branding.favicon_svg(color), content_type="image/svg+xml")
    response["Cache-Control"] = "public, max-age=300"
    return response


def app_manifest(request):
    """The web app manifest: name, colors and icons for 'Add to Home Screen' (public: phones fetch it before sign-in)."""
    import json as _json

    from django.http import HttpResponse

    from . import app_icon, branding

    brand = branding.current(request)
    v = branding._version(brand)
    response = HttpResponse(_json.dumps(app_icon.manifest(brand, v)), content_type="application/manifest+json")
    response["Cache-Control"] = "public, max-age=300"
    return response


def service_worker(request):
    """The offline shell (public like the manifest; it only saves the crew pages the person opens themselves)."""
    from django.http import HttpResponse
    from django.template.loader import render_to_string

    response = HttpResponse(render_to_string("core/sw.js"), content_type="application/javascript")
    response["Cache-Control"] = "no-cache"
    response["Service-Worker-Allowed"] = "/"
    return response


def app_icon_png(request, size):
    from django.http import Http404, HttpResponse

    from . import app_icon, branding

    if size not in app_icon.SIZES:
        raise Http404
    response = HttpResponse(app_icon.png(branding.current(request), size), content_type="image/png")
    response["Cache-Control"] = "public, max-age=300"
    return response


# --------------------------------------------------------------------------
# Dashboard (landing page after sign-in)
# --------------------------------------------------------------------------
def _sched_default(request, here):
    """r399: for the "Make this my default" button on the three schedule views."""
    from . import schedule_pref
    return {"here": here, "is_default": schedule_pref.get(request.user) == here, "name": schedule_pref.VIEWS[here][0], "next": request.get_full_path()}


def _may(user, model):
    return user.has_perm(f"core.view_{model}") or user.has_perm(f"core.change_{model}")


def _backup_warning(request):
    """Owners see a nudge if there is no recent backup; everyone else sees nothing."""
    if not backup.can_manage(request):
        return ""
    from . import cloud
    partial = cloud.half_configured()
    if partial:
        return "Cloud storage is only partly set up (missing " + ", ".join(partial) + "), so photos are still being saved on the server's disk."
    state, last = backup.status()
    if state == "none":
        return "There are no backups of your data yet."
    if state == "stale":
        return f"The last backup was {last['when']:%b} {last['when'].day} at {last['when']:%I:%M %p}. Backups may have stopped."
    return ""


def _card_links(d, u, show):
    """Where each dashboard card goes when clicked (stats get .url; the money cards go in d.owed_urls). Only to pages the viewer may open."""
    jobs, invoices = reverse("admin:core_job_changelist"), reverse("admin:core_invoice_changelist")
    on_date = lambda field: f"?{urlencode({field + '__gte': d.start.isoformat(), field + '__lt': (d.end + timedelta(days=1)).isoformat()})}"
    lo, hi = dash._dt_range(d.start, d.end)
    on_time = lambda field: f"?{urlencode({field + '__gte': str(lo), field + '__lt': str(hi)})}"
    urls = {}
    if show["pipeline"]:
        urls.update(sold=jobs + on_date("sold_at"), jobs_sold=jobs + on_date("sold_at"), completed=jobs + on_date("completed_at"), new_jobs=jobs + on_time("created_at"))
    if _may(u, "contact"):
        urls["new_customers"] = reverse("admin:core_contact_changelist") + on_time("created_at")
    if show["money"]:
        urls["collected"] = invoices + on_date("payments__received_at")
    for s in d.stats:
        s.url = urls.get(s.key, "")
    for row in d.stages:
        row["url"] = f"{jobs}?stage__id__exact={row['id']}" if show["pipeline"] else ""
    d.owed_urls = {"owed": reverse("unpaid_invoices"), "overdue": reverse("unpaid_invoices") + "?show=overdue", "drafts": invoices + "?status__exact=draft"} if show["money"] else {}


def _clocked_with_links(u):
    if not _may(u, "timeentry"):
        return None
    rows = myday.clocked_in_now()
    for c in rows:
        c["job_url"] = reverse("admin:core_job_change", args=[c["job_id"]]) if (c["job_id"] and _may(u, "job")) else ""
    return rows


def dashboard(request):
    from . import tasks as tasks_mod
    from . import deliveries as deliveries_mod
    backup.auto_backup_if_due()
    u = request.user
    show = {
        "schedule": _may(u, "scheduleentry"),
        "pipeline": _may(u, "job"),
        "money": _may(u, "invoice") and _may(u, "payment"),
    }
    show["activity"] = show["pipeline"]
    if not any(show.values()) and myday.employee_for(u):
        from django.shortcuts import redirect
        return redirect("field_mode")                # crew members have no company numbers: Field mode (with a link to My day) is their home page
    d = dash.build_dashboard(
        request.GET.get("range") or dash.default_range(),
        schedule=show["schedule"], pipeline=show["pipeline"], money=show["money"], activity=show["activity"],
    )
    for row in (d.schedule or {}).get("today", []):
        row["url"] = reverse("admin:core_scheduleentry_change", args=[row["id"]])
        row["job_url"] = reverse("admin:core_job_change", args=[row["job_id"]]) if show["pipeline"] else ""
    for a in d.activity:
        a["url"] = reverse("admin:core_job_change", args=[a["job_id"]]) if a["job_id"] else ""
    _card_links(d, u, show)
    if show["schedule"]:
        d.weather = weather.watch(d.today)
    name = (u.first_name or u.get_username()).strip()
    today = d.today
    may_time = _may(u, "timeentry")
    sched_url, admin_url = reverse("schedule_board"), lambda n: reverse(f"admin:core_{n}_changelist")
    needs = attention.build_attention(
        d, schedule=show["schedule"], pipeline=show["pipeline"], money=show["money"], time_clock=may_time, corrections=u.has_perm("core.change_timeentry"), claims=roles.may_claims(u),
        tasks=tasks_mod.may_see_all(u), materials=deliveries_mod.may_see(u), people=show["pipeline"] and _may(u, "job"),
        quickbooks=u.has_perm("core.change_qbdlink"),          # r371: owners: things waiting to go to QuickBooks
        urls={
            "job_people": reverse("job_people"),
            "deliveries": reverse("deliveries"), "materials_worklist": reverse("deliveries") + "#dl-need", "gantt": reverse("gantt"),
            "tasks": reverse("tasks") + "?who=all", "stuck": reverse("stuck_jobs"),
            "claims": reverse("claims_tracker"),
            "unassigned": f"{reverse('visit_list')}?unassigned=1", "schedule": sched_url,
            "past_visits": f"{reverse('visit_list')}?{urlencode({'when': 'past', 'status': 'active'})}",
            "pipeline": reverse("pipeline_board"), "estimates": reverse("follow_ups") + f"?days={attention.ESTIMATE_WAIT_DAYS}",
            "invoices": reverse("unpaid_invoices") + "?show=overdue",
            "time_corrections": reverse("time_corrections"), "open_clock": admin_url("timeentry") + "?clock_out__isempty=1", "approve_hours": admin_url("timeentry") + "?approved_at__isempty=1",
        },
    ) if (any(show.values()) or may_time or roles.may_claims(u)) else []
    checked = any(show.values()) or may_time or roles.may_claims(u)
    context = {
        **admin.site.each_context(request),
        "title": "Dashboard",
        "d": d,
        "show": show,
        "any_section": any(show.values()),
        "company": branding.site_title(request),
        "hello": f"{dash.greeting()}, {name}",
        "date_line": f"{today:%A}, {today:%B} {today.day}, {today.year}",
        "ranges": dash.RANGES,
        "links": {
            "pipeline": reverse("pipeline_board"), "schedule": reverse("schedule_board"), "visits": reverse("visit_list"),
            "unassigned": f"{reverse('visit_list')}?unassigned=1", "customers": reverse("customer_directory"),
            "jobs": reverse("admin:core_job_changelist"), "invoices": reverse("admin:core_invoice_changelist"), "unpaid": reverse("unpaid_invoices"),
            "apps": reverse("apps_index"),
            "week": f"{reverse('visit_list')}?{urlencode({'when': 'upcoming', 'status': 'active'})}",
            "estimates": admin_url("estimate") + "?status__exact=sent" if _may(u, "estimate") else "",
            "open_clock": admin_url("timeentry") + "?clock_out__isempty=1",
        },
        "backup_warning": _backup_warning(request),
        "backups_url": reverse("backups"),
        "can_add_customer": u.has_perm("core.add_contact"),
        "can_add_job": u.has_perm("core.add_job"),
        "add_customer_url": reverse("admin:core_contact_add"),
        "can_add_estimate_visit": u.has_perm("core.add_scheduleentry"),
        "add_estimate_visit_url": f"{reverse('admin:core_scheduleentry_add')}?kind=estimate&day={timezone.localdate().isoformat()}",
        "add_job_url": reverse("admin:core_job_add"),
        "can_pipeline": show["pipeline"],
        "can_schedule": show["schedule"],
        "can_customers": _may(u, "contact"),
        "clocked_in": _clocked_with_links(u),
        "needs": needs, "needs_checked": checked,
        "myday_url": reverse("myday") if myday.employee_for(u) else "",
        "office_clock": myday.office_clock(myday.employee_for(u)),      # r372: hourly office staff clock in here
        "clock_url": reverse("myday_clock"),
    }
    return render(request, "core/dashboard.html", context)


# --------------------------------------------------------------------------
# My day (crew page + time clock)
# --------------------------------------------------------------------------
def _myday_target(request):
    """(employee to show, read_only). Managers may look at anybody's day, read-only."""
    from .models import Employee

    me = myday.employee_for(request.user)
    scope = myday.peek_scope(request.user)
    asked = request.GET.get("as", "")
    if (scope is None or scope) and asked.isdigit():
        other = Employee.objects.filter(pk=int(asked), active=True).first()
        if other and scope is not None and other.pk not in scope:
            other = None
        if other and (not me or other.pk != me.pk):
            return other, True
    return me, False


def _peek_people(scope):
    from .models import Employee

    people = Employee.objects.filter(active=True).order_by("name")
    return people if scope is None else people.filter(pk__in=scope)


def _crew_note_cfg(user):
    """What the shared crew "Add a note" box needs (core/templates/core/_crew_note.html): where to post, and the dictation settings."""
    from . import voice
    return {"url": reverse("myday_note"), "voice": voice.cfg(reverse("voice_transcribe")), "uid": user.pk}


def my_day(request):
    backup.auto_backup_if_due()
    emp, read_only = _myday_target(request)
    scope = myday.peek_scope(request.user)
    can_peek = scope is None or bool(scope)

    context = {
        **admin.site.each_context(request),
        "title": "My day",
        "emp": emp, "read_only": read_only, "can_peek": can_peek,
        "people": _peek_people(scope) if can_peek else [],
        "viewing": emp.pk if emp else "",
        "employees_url": reverse("admin:core_employee_changelist"),
    }
    if emp:
        context["day"] = myday.build_my_day(emp)
        context["date_line"] = f"{context['day'].today:%A}, {context['day'].today:%B} {context['day'].today.day}"
        context["weather_note"] = weather.today_note(context["day"].today) if not read_only else ""
        context["clock_url"] = reverse("myday_clock")
        context["geofence_on"] = geofence.enabled(request)
        context["visit_url"] = reverse("myday_visit")
        context["item_url"] = reverse("visit_item")
        context["correction_url"] = reverse("myday_correction")
        if not read_only:
            context["note_cfg"] = _crew_note_cfg(request.user)
            from .models import Note
            mine = {}
            for n in Note.objects.filter(visit_id__in=[v["id"] for v in context["day"].today_visits], author=request.user).order_by("created_at"):
                mine.setdefault(n.visit_id, []).append({"when": timezone.localtime(n.created_at).strftime("%I:%M %p").lstrip("0"), "body": n.body})
            for v in context["day"].today_visits:
                v["my_notes"] = mine.get(v["id"], [])
            from . import mentions as mentions_mod
            context["mention_rows"] = [{"id": m.pk, "who": (m.note.author.get_full_name() or m.note.author.get_username()) if m.note.author_id else "Someone", "job": m.note.job.job_number,
                                        "customer": m.note.job.primary_contact.name, "html": mentions_mod.render_html(m.note.body[:300])} for m in mentions_mod.for_employee(emp, unseen_only=True, limit=5)]
            context["mentions_url"] = reverse("mentions")
            from . import tasks as tasks_mod
            n = tasks_mod.counts_for(emp)
            if n["overdue"] or n["today"]:
                bits = [f"{n['today']} due today"] if n["today"] else []
                if n["overdue"]:
                    bits.append(f"{n['overdue']} overdue")
                context["task_banner"] = {"text": " and ".join(bits), "url": reverse("tasks")}
        from . import checklists
        context["checklist_templates"] = [{"id": t.pk, "name": t.name} for t in checklists.templates_for_picker()] if not read_only else []
    return render(request, "core/my_day.html", context)


def field_mode(request):
    """A few giant buttons for crew on a roof: today's photos, directions, calls. Own day only."""

    emp, read_only = _myday_target(request)
    scope = myday.peek_scope(request.user)
    can_peek = scope is None or bool(scope)
    context = {
        **admin.site.each_context(request), "title": "Field mode", "emp": emp, "read_only": read_only, "can_peek": can_peek,
        "people": _peek_people(scope) if can_peek else [],
    }
    if emp:
        day = myday.build_my_day(emp)
        phone = (branding.current(request).company_phone or "").strip()
        for v in day.today_visits:
            v["photo_url"] = f"{reverse('job_photos', args=[v['job_id']])}?camera=1&visit={v['id']}"
        if not read_only:           # r198: can this visit's customer be texted "on my way" right now?
            from . import on_my_way
            from .models import ScheduleEntry
            entries = ScheduleEntry.objects.select_related("job__primary_contact", "job__site").in_bulk([v["id"] for v in day.today_visits])
            for v in day.today_visits:
                v["omw"] = on_my_way.status(entries[v["id"]]) if v["id"] in entries else None
        context.update(
            weather_note=weather.today_note(day.today) if not read_only else "",
            day=day, myday_url=reverse("myday") + (f"?as={emp.pk}" if read_only else ""),
            office_phone=phone, office_tel="".join(ch for ch in phone if ch.isdigit() or ch == "+"),
            date_line=f"{day.today:%A}, {day.today:%B} {day.today.day}",
            geofence_on=geofence.enabled(request), clock_url=reverse("myday_clock"), search_url=reverse("field_job_search"), note_url=reverse("myday_note"), omw_url=reverse("myday_on_my_way"), note_cfg=_crew_note_cfg(request.user) if not read_only else None,
            omw_minutes=on_my_way_minutes(),
        )
    return render(request, "core/field_mode.html", context)


def field_job_search(request):
    """Type a few letters of a job number, name or street; get open jobs back to clock in on. Same jobs My day's picker already lists."""
    if not myday.employee_for(request.user):
        return _fail("Your login isn't linked to an employee yet. Ask the office.", 403)
    return JsonResponse({"ok": True, "jobs": myday.search_jobs(request.GET.get("q", ""))})


def _myday_post(request):
    """Shared checks for the crew endpoints. Returns (employee, data) or a JsonResponse."""
    if request.method != "POST":
        return _fail("POST required.", 405)
    emp = myday.employee_for(request.user)
    if not emp:
        return _fail("Your login isn't linked to an employee yet. Ask the office.", 403)
    try:
        return emp, _json_body(request)
    except moves.MoveError as exc:
        return _fail(str(exc))


def on_my_way_minutes():
    from . import on_my_way
    return on_my_way.MINUTES


def my_day_on_my_way(request):
    """Field page > On my way: text today's customer that the crew is heading over."""
    got = _myday_post(request)
    if isinstance(got, JsonResponse):
        return got
    emp, data = got
    from . import on_my_way
    try:
        row = on_my_way.send(emp, data.get("visit"), data.get("minutes"))
    except on_my_way.OnMyWayError as exc:
        return _fail(str(exc))
    return JsonResponse({"ok": True, "summary": f"Texted {row.schedule_entry.job.primary_contact.name}."})


def my_day_note(request):
    """Field page > Add a note: a short note on a job, written as the signed-in crew member."""
    got = _myday_post(request)
    if isinstance(got, JsonResponse):
        return got
    emp, data = got
    try:
        res = myday.add_note(emp, request.user, data.get("job"), data.get("body"), data.get("visit"))
    except myday.ClockError as exc:
        return _fail(str(exc))
    from .models import Note
    admin.site._registry[Note].log_addition(request, res["obj"], [{"added": {}}])
    return JsonResponse({"ok": True, "summary": res["summary"]})


def my_day_clock(request):
    got = _myday_post(request)
    if isinstance(got, JsonResponse):
        return got
    emp, data = got
    action = data.get("action")
    try:
        if action == "in":
            res = myday.clock_in(emp, data.get("job"), data.get("visit"), activity=data.get("activity") or "job", geo=geofence.read(data))
            return JsonResponse({"ok": True, "summary": res["summary"] + (" Visit started." if res["started_visit"] else ""), "undo": {"action": "undo", "kind": "in", "entry": res["entry"].pk}})
        if action == "out":
            res = myday.clock_out(emp, data.get("break_minutes", 0), geo=geofence.read(data))
            return JsonResponse({"ok": True, "summary": res["summary"], "undo": {"action": "undo", "kind": "out", "entry": res["entry"].pk}})
        if action == "undo":
            kind = myday.undo_clock(emp, data.get("kind"), data.get("entry"))
            return JsonResponse({"ok": True, "summary": "Undone." if kind else "Already gone."})
        return _fail("The request was not understood. Refresh the page and try again.")
    except myday.ClockError as exc:
        return _fail(str(exc))
    except moves.MoveError as exc:
        return _fail(str(exc))


def visit_item(request):
    """Tick or untick one work item on a visit: the office (change work items) or someone who is on that visit."""
    from .models import VisitLine

    if request.method != "POST":
        return _fail("POST required.", 405)
    try:
        data = _json_body(request)
    except moves.MoveError as exc:
        return _fail(str(exc))
    item_id, done = data.get("item"), data.get("done")
    item = VisitLine.objects.select_related("visit__job", "visit__assigned_crew").filter(pk=item_id).first() if isinstance(item_id, int) and not isinstance(item_id, bool) else None
    if not item or not isinstance(done, bool):
        return _fail("That work item was not found. Refresh the page.")
    emp = myday.employee_for(request.user)
    if not (request.user.has_perm("core.change_visitline") or (emp and myday.is_mine(emp, item.visit))):
        return _fail("That work isn't on your schedule.", 403)
    if item.done != done:
        item.done = done
        item.save(update_fields=["done", "updated_at"])
        admin.site._registry[ScheduleEntry].log_change(request, item.visit, f"Work item {'done' if done else 'not done'}: {item.text}.")
    return JsonResponse({"ok": True, "done": item.done, "summary": f"{'Done' if done else 'Not done'}: {item.text}"})


def my_day_visit(request):
    got = _myday_post(request)
    if isinstance(got, JsonResponse):
        return got
    emp, data = got
    try:
        res = myday.set_visit_status(emp, data.get("visit"), data.get("status"))
    except myday.ClockError as exc:
        return _fail(str(exc))
    admin.site._registry[ScheduleEntry].log_change(request, res["entry"], f"My day: {res['summary']}.")
    return JsonResponse({"ok": True, "summary": res["summary"]})


def my_day_correction(request):
    """Crew: ask the office to fix a time, add a forgotten shift, or take a request back."""
    got = _myday_post(request)
    if isinstance(got, JsonResponse):
        return got
    emp, data = got
    action = data.get("action")
    try:
        if action == "fix":
            c = corrections.request_fix(emp, data.get("entry"), data.get("clock_in"), data.get("clock_out"), data.get("break_minutes", 0), data.get("reason"))
            return JsonResponse({"ok": True, "summary": "Sent to the office. Your hours change once they approve it.", "id": c.pk})
        if action == "add":
            c = corrections.request_add(emp, data.get("job"), data.get("clock_in"), data.get("clock_out"), data.get("break_minutes", 0), data.get("reason"))
            return JsonResponse({"ok": True, "summary": "Sent to the office. The shift is added once they approve it.", "id": c.pk})
        if action == "withdraw":
            corrections.withdraw(emp, data.get("id"))
            return JsonResponse({"ok": True, "summary": "Request withdrawn."})
        return _fail("The request was not understood. Refresh the page and try again.")
    except corrections.CorrectionError as exc:
        return _fail(str(exc))


def time_corrections_page(request):
    """Office: the waiting requests to fix hours, with Approve / Deny, and the recent ones already decided."""
    from django.core.exceptions import PermissionDenied

    if not request.user.has_perm("core.change_timeentry"):
        raise PermissionDenied
    context = {
        **admin.site.each_context(request),
        "title": "Time corrections",
        "page": corrections.review_page(),
        "decide_url": reverse("time_correction_decide"),
        "entries_url": reverse("admin:core_timeentry_changelist"),
    }
    return render(request, "core/time_corrections.html", context)


def time_correction_decide(request):
    if request.method != "POST":
        return _fail("POST required.", 405)
    if not request.user.has_perm("core.change_timeentry"):
        return _fail("You don't have permission to approve time.", 403)
    try:
        data = _json_body(request)
        c = corrections.decide(data.get("id"), request.user, data.get("decision"), data.get("note", ""))
    except (moves.MoveError, corrections.CorrectionError) as exc:
        return _fail(str(exc))
    if c.time_entry_id:
        admin.site._registry[TimeEntry].log_change(request, c.time_entry, f"Time correction {c.get_status_display().lower()}: {c.employee.name}.")
    return JsonResponse({"ok": True, "summary": f"{c.employee.name}: {c.get_status_display().lower()}."})


def reminders_page(request):
    """Office: the next two days of visits, who would be texted, and a Send button for each."""
    from django.core.exceptions import PermissionDenied

    if not request.user.has_perm("core.change_scheduleentry"):
        raise PermissionDenied
    brand = branding.current(request)
    rows = reminders.plan(days=1 + 1)
    local = timezone.localdate()
    days = {}
    for r in rows:
        d = timezone.localtime(r["entry"].starts_at).date()
        days.setdefault(d, []).append(r)
    groups = [{"label": "Today" if d == local else "Tomorrow" if d == local + timedelta(days=1) else f"{d:%A}", "date": d, "rows": rs} for d, rs in sorted(days.items())]
    recent = list(reminders.ReminderSent.objects.select_related("contact", "schedule_entry__job")[:12])
    context = {
        **admin.site.each_context(request),
        "title": "Reminder texts",
        "groups": groups,
        "recent": recent,
        "configured": sms.configured(),
        "auto_on": brand.reminders_on,
        "send_hour": brand.reminder_send_hour,
        "send_url": reverse("reminder_send"),
        "branding_url": reverse("admin:core_brandsettings_changelist"),
        "can_branding": request.user.has_perm("core.change_brandsettings"),
    }
    return render(request, "core/reminders.html", context)


def reminder_send(request):
    if request.method != "POST":
        return _fail("POST required.", 405)
    if not request.user.has_perm("core.change_scheduleentry"):
        return _fail("You don't have permission to send reminders.", 403)
    try:
        data = _json_body(request)
        entry_id = data.get("entry")
        if isinstance(entry_id, bool) or not isinstance(entry_id, int):
            return _fail("The request was not understood. Refresh the page and try again.")
        row = reminders.send_one(entry_id, manual=True)
    except (moves.MoveError, sms.SmsError) as exc:
        return _fail(str(exc))
    except ScheduleEntry.DoesNotExist:
        return _fail("That visit no longer exists. Refresh the page.", 404)
    admin.site._registry[ScheduleEntry].log_change(request, row.schedule_entry, f"Reminder text sent to {row.to_number}.")
    return JsonResponse({"ok": True, "summary": f"Reminder sent to {row.contact.name if row.contact else row.to_number}."})


def saved_filters_api(request):
    """The saved-views bar on list pages: GET lists them for a page, POST saves or deletes one."""
    try:
        if request.method == "GET":
            return JsonResponse({"ok": True, "filters": saved_filters.listing(request.user, request.GET.get("path", ""))})
        if request.method != "POST":
            return _fail("GET or POST required.", 405)
        data = _json_body(request)
        if data.get("action") == "save":
            f, created = saved_filters.save(request.user, data.get("path"), data.get("name"), data.get("query"), data.get("shared"))
            return JsonResponse({"ok": True, "summary": f"Saved \"{f.name}\".", "filters": saved_filters.listing(request.user, f.path)})
        if data.get("action") == "delete":
            f = saved_filters.delete(request.user, data.get("id"))
            return JsonResponse({"ok": True, "summary": f"Removed \"{f.name}\".", "filters": saved_filters.listing(request.user, f.path)})
        return _fail("The request was not understood. Refresh the page and try again.")
    except (moves.MoveError, saved_filters.SavedFilterError) as exc:
        return _fail(str(exc))


def profit_report(request):
    """Job profit: contract, collected, costs and margin per job, with totals by job type and sales rep. CSV and print views."""
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponse

    from .roles import may_profit

    if not may_profit(request.user):
        raise PermissionDenied
    report = profit.build(request.GET)
    f = report["filters"]
    keep = {k: v for k, v in {"basis": f["basis"], "period": f["period"], "sort": f["sort"], "type": f["type"], "rep": f["rep"] or "", "q": f["q"]}.items() if v}
    query = urlencode(keep)
    if request.GET.get("format") == "csv":
        resp = HttpResponse(profit.as_csv(report), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="job-profit-{timezone.localdate():%Y%m%d}.csv"'
        return resp
    lo, hi = report["range"]
    label = dict(profit.PERIODS)[f["period"]] + (f" ({lo:%b} {lo.day}, {lo.year} to {hi:%b} {hi.day}, {hi.year})" if lo else "")
    context = {
        "r": report, "f": f, "bases": profit.BASES, "periods": profit.PERIODS, "sorts": profit.SORTS,
        "types": Job.JobType.choices, "reps": profit.reps(), "label": label, "basis_label": dict(profit.BASES)[f["basis"]],
        "csv_url": f"{reverse('profit_report')}?{query}&format=csv", "print_url": f"{reverse('profit_report')}?{query}&print=1",
        "company": branding.site_title(request),
    }
    if request.GET.get("print") == "1":
        return render(request, "core/profit_print.html", context)
    context.update(admin.site.each_context(request), title="Job profit")
    return render(request, "core/profit.html", context)


def _may_invoices(user):
    return user.has_perm("core.view_invoice") or user.has_perm("core.change_invoice")


def unpaid_invoices(request):
    """Who owes us money: past-due invoices first, most overdue on top, with call / text / email buttons."""
    from django.core.exceptions import PermissionDenied

    if not _may_invoices(request.user):
        raise PermissionDenied
    show = "overdue" if request.GET.get("show") == "overdue" else "all"
    context = {
        **admin.site.each_context(request),
        "title": "Unpaid invoices",
        "r": receivables.build(show=show),
        "invoices_url": reverse("admin:core_invoice_changelist"),
    }
    return render(request, "core/unpaid.html", context)


def invoice_print(request, pk):
    from django.core.exceptions import PermissionDenied
    from django.shortcuts import get_object_or_404

    if not _may_invoices(request.user):
        raise PermissionDenied
    inv = get_object_or_404(Invoice, pk=pk)
    from django.contrib import messages

    from . import estimates as _est, invoice_share as _share, pay_apps, send_link

    doc = invoices.build(inv, request)
    info = _share.summary(inv)
    can_share = request.user.has_perm("core.change_invoice") and inv.status != Invoice.Status.VOID
    context = {
        "doc": doc,
        "can_share": can_share, "share": info, "share_url": _share.public_url(inv, request) if info["live"] else "",
        "share_text": _share.share_text(inv, request) if info["live"] else "",
        "sl": send_link.form_context("invoice", inv, request, show_email=False) if can_share and info["live"] else None, "next_url": request.get_full_path(),
        "email_ready": _est.email_ready(), "to": doc["customer_email"],
        "edit_app_url": reverse("pay_app_edit", args=[inv.pk]) if request.user.has_perm("core.change_invoice") and pay_apps.can_edit(inv) else "",
        "subject": _share.default_subject(doc), "message": _share.default_message(doc),
        "flash": list(messages.get_messages(request)),
        "edit_url": reverse("admin:core_invoice_change", args=[inv.pk]) if request.user.has_perm("core.change_invoice") else "",
        "pay_url": reverse("payment_new", args=[inv.pk]) if request.user.has_perm("core.add_payment") and inv.status != Invoice.Status.VOID else "",
        "credit_url": reverse("credit_new", args=[inv.pk]) if request.user.has_perm("core.add_creditmemo") and inv.status == Invoice.Status.SENT else "",
        "refund_url": reverse("refund_new", args=[inv.pk]) if request.user.has_perm("core.add_creditmemo") and credits.refundable_cents(inv) > 0 else "",
        "owed_back": _est.money(credits.refundable_cents(inv)), "can_void_credit": request.user.has_perm("core.change_creditmemo"),
        "job_url": reverse("admin:core_job_change", args=[inv.job_id]) if request.user.has_perm("core.view_job") or request.user.has_perm("core.change_job") else "",
    }
    return render(request, "core/invoice_print.html", context)


def day_sheet(request):
    """Printable sheet for each crew for one day: where to go, when, who to call, gate codes, notes."""
    from django.core.exceptions import PermissionDenied

    if not request.user.has_perm("core.view_scheduleentry") and not request.user.has_perm("core.change_scheduleentry"):
        raise PermissionDenied
    local = timezone.localtime()
    default = local.date() + timedelta(days=1 if local.hour >= 14 else 0)         # in the afternoon you want tomorrow's sheet
    day = _parse_date(request.GET.get("date"), default)
    sheet = daysheet.build(day)
    base = reverse("day_sheet")
    context = {
        "sheet": sheet, "day": day, "day_label": f"{day:%A}, {day:%B} {day.day}, {day.year}",
        "prev_url": f"{base}?date={day - timedelta(days=1)}", "next_url": f"{base}?date={day + timedelta(days=1)}",
        "today_url": f"{base}?date={local.date()}", "tomorrow_url": f"{base}?date={local.date() + timedelta(days=1)}",
        "company": branding.site_title(request), "back_url": reverse("schedule_board"),
    }
    oc = oncall.for_date(day)
    context["oncall"] = oncall.words(oc) if oc else ""
    return render(request, "core/day_sheet.html", context)


def crew_days(request):
    """Everyone's day at a glance; each person opens their My day page, read-only."""
    from django.core.exceptions import PermissionDenied

    if not myday.can_peek(request):
        raise PermissionDenied
    scope = myday.peek_scope(request.user)
    rows = myday.crew_overview(scope=scope)
    for r in rows:
        r["url"] = f"{reverse('myday')}?as={r['id']}"
    context = {
        **admin.site.each_context(request),
        "title": "Crew days" if scope is None else "My crew",
        "rows": rows,
        "working": sum(1 for r in rows if r["visit_count"]),
        "clocked": sum(1 for r in rows if r["clocked_in"]),
        "employees_url": reverse("admin:core_employee_changelist"),
    }
    return render(request, "core/crew_days.html", context)


def backups_page(request):
    """Owner-only: see the backups, make one now, download one."""
    from django.contrib import messages
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponseRedirect

    if not backup.can_manage(request):
        raise PermissionDenied
    if request.method == "POST":
        try:
            r = backup.make_backup(include_media=request.POST.get("media") == "1")
            messages.success(request, f"Backup saved: {r.path.name} ({backup.human_size(r.size)}).")
            for w in r.warnings:
                messages.warning(request, w)
        except backup.BackupError as e:
            messages.error(request, str(e))
        return HttpResponseRedirect(reverse("backups"))
    from . import cloud, offsite, restore_drill
    state, last = backup.status()
    rows = backup.list_backups()
    for b in rows:
        b["size_text"] = backup.human_size(b["size"])
        b["url"] = reverse("backup_download", args=[b["name"]])
    extra = backup.extra_dir()
    total_records, biggest = backup.table_sizes()
    context = {
        **admin.site.each_context(request),
        "title": "Backups",
        "total_records": total_records,
        "biggest": biggest,
        "rows": rows,
        "state": state,
        "last": last,
        "folder": str(backup.backup_dir()),
        "extra": str(extra) if extra else "",
        "media_exists": backup.has_media() and not cloud.active(),
        "cloud_on": cloud.active(),
        "cloud_bucket": cloud.bucket_name(),
        "cloud_partial": cloud.half_configured(),
        "cloud_pending": len(cloud.pending()) if cloud.active() else 0,
        "cloud_local": len(cloud.local_names()),
        "offsite": offsite.summary(),
        "drill": restore_drill.summary(),
    }
    return render(request, "core/backups.html", context)


def backup_drill(request):
    """Owner-only: start a restore drill (a backup loaded into a throwaway scratch database, checked, and deleted). Changes nothing live."""
    from django.contrib import messages
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponseRedirect

    from . import restore_drill
    if not backup.can_manage(request):
        raise PermissionDenied
    if request.method == "POST":
        name = request.POST.get("name") or None
        try:
            row = restore_drill.start(name, request.user)
            messages.success(request, f"The restore drill has started on {row.backup_name}. It takes a few minutes; this page shows the result when it is done. Nothing live is touched.")
        except restore_drill.DrillError as e:
            messages.error(request, str(e))
    return HttpResponseRedirect(reverse("backups"))


def cloud_action(request, action):
    """Owner-only buttons on the Backups page: test the bucket, copy older files into it, free the disk."""
    from django.contrib import messages
    from django.core.exceptions import PermissionDenied
    from django.http import Http404, HttpResponseRedirect

    from . import cloud

    if not backup.can_manage(request):
        raise PermissionDenied
    if request.method != "POST" or action not in ("test", "copy", "free", "offsite"):
        raise Http404
    if action == "test":
        ok, msg = cloud.test_connection()
        (messages.success if ok else messages.error)(request, msg)
    elif not cloud.active():
        messages.error(request, "Cloud storage is not switched on yet, so there is nothing to copy to.")
    elif action == "offsite":
        from . import offsite
        try:
            r = offsite.sync()
        except Exception as exc:
            messages.error(request, "Copying stopped: " + cloud._plain_error(exc))
        else:
            for n, why in r["failed"][:5]:
                messages.error(request, f"Could not copy {n}: {why}")
            if r["copied"]:
                messages.success(request, f"Copied {r['copied']} backup{'s' if r['copied'] != 1 else ''} to the bucket.")
            elif not r["failed"]:
                messages.success(request, "The bucket already has a copy of every backup.")
    elif action == "copy":
        try:
            r = cloud.copy_to_cloud(budget_seconds=20)
        except Exception as exc:
            messages.error(request, "Copying stopped: " + cloud._plain_error(exc))
        else:
            if r["copied"]:
                messages.success(request, f"Copied {r['copied']} file{'s' if r['copied'] != 1 else ''} to the bucket ({backup.human_size(r['bytes'])}).")
            for n, why in r["failed"][:5]:
                messages.error(request, f"Could not copy {n}: {why}")
            if r["remaining"]:
                messages.warning(request, f"{r['remaining']} more still to copy \u2014 press the button again to continue.")
            elif not r["failed"]:
                messages.success(request, "Everything that was saved on the server's disk is now in the bucket.")
    else:
        left = cloud.pending()
        if left:
            messages.error(request, f"{len(left)} file{'s are' if len(left) != 1 else ' is'} not in the bucket yet, so nothing was removed. Copy them first.")
        else:
            n = cloud.remove_copied_local()
            messages.success(request, f"Removed {n} copied file{'s' if n != 1 else ''} from the server's disk. They are safe in the bucket.")
    return HttpResponseRedirect(reverse("backups"))


def backup_download(request, name):
    from django.core.exceptions import PermissionDenied
    from django.http import FileResponse, Http404

    if not backup.can_manage(request):
        raise PermissionDenied
    if not backup.valid_name(name):
        raise Http404
    path = backup.backup_dir() / name
    if not path.is_file():
        raise Http404
    return FileResponse(open(path, "rb"), as_attachment=True, filename=name)


_INLINE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf"}
_ICON_TYPES = {"image/svg+xml", "image/x-icon", "image/vnd.microsoft.icon"}
_LOCKDOWN = "default-src 'none'; style-src 'unsafe-inline'; sandbox"      # an uploaded file can never run scripts


def media_file(request, path):
    """
    Serve an uploaded file. Brand logos are public (the login page needs them);
    everything else (job files and photos) needs a staff login. Only a few safe
    types open in the browser; anything else downloads.

    Files saved on the server's disk are sent from here. When cloud storage (R2) is on, files are
    sent as a redirect to a short-lived private link, except logos and anything the page needs to
    draw on (?edit / ?proxy), which are passed through so they stay on this address.
    """
    import mimetypes
    import posixpath

    from django.conf import settings
    from django.http import FileResponse, Http404, HttpResponseRedirect
    from django.utils._os import safe_join

    from . import cloud

    public = path.startswith("brand/")
    if not public and not (request.user.is_authenticated and request.user.is_staff):
        raise Http404
    if path.startswith("receipts/") and not (request.user.has_perm("core.view_bill") or request.user.has_perm("core.change_bill")):
        raise Http404                       # bill receipts: only logins that may see bills
    if path.startswith("sub_docs/") and not (request.user.has_perm("core.view_subcontractor") or request.user.has_perm("core.change_subcontractor")):
        raise Http404                                            # W-9s carry tax ID numbers: only people who may see subcontractors
    if "\\" in path or "\x00" in path or path.startswith("/") or ".." in path.split("/") or posixpath.normpath(path) != path:
        raise Http404
    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    download = ctype not in _INLINE_TYPES and ctype not in _ICON_TYPES

    def headers(resp):
        resp["Content-Security-Policy"] = _LOCKDOWN
        resp["Cache-Control"] = "public, max-age=3600" if public else "private, max-age=0"
        return resp

    try:
        local = safe_join(settings.MEDIA_ROOT, path)
    except Exception:
        raise Http404
    import os
    on_disk = os.path.isfile(local)

    if cloud.active():
        store = cloud.storage()
        if not (on_disk and not store.exists(path)):             # a file only the disk has (not copied yet) is sent from the disk below
            wants_bytes = public or "edit" in request.GET or "proxy" in request.GET
            if not wants_bytes:
                if ctype == "image/svg+xml":
                    download = True                              # never open an uploaded SVG on its own address
                url = store.signed_url(path, expire=900, content_type=ctype if download else None, attachment=download)   # pictures keep the type they were saved with
                resp = HttpResponseRedirect(url)
                resp["Cache-Control"] = "private, max-age=300"
                return resp
            try:
                fh = store.open(path, "rb")
            except (FileNotFoundError, OSError):
                raise Http404
            except Exception:                                    # the bucket answered "no such key" or refused
                raise Http404
            return headers(FileResponse(fh, content_type=ctype, as_attachment=download))
    if not on_disk:
        raise Http404
    return headers(FileResponse(open(local, "rb"), content_type=ctype, as_attachment=download))


def landing(request):
    """The page at the bare address (app.example.com/): the company name and a Sign in button. Nothing private is shown."""
    from django.conf import settings
    from django.shortcuts import render

    from . import branding
    b = branding.current(request)
    return render(request, "core/landing.html", {"name": branding.site_title(request), "color": b.primary_color or branding.STOCK_COLOR,
                                                 "logo": branding._url(b.logo), "demo": getattr(settings, "DEMO_MODE", False),
                                                 "stock": branding.is_stock_name(b.company_name)})


def legacy_admin_redirect(request, rest=""):
    """Old addresses (/admin/...) keep working: bookmarks, home-screen shortcuts and links in old emails land on /app/... instead."""
    from django.http import HttpResponseRedirect

    target = "/app/" + rest
    if request.META.get("QUERY_STRING"):
        target += "?" + request.META["QUERY_STRING"]
    resp = HttpResponseRedirect(target)
    if request.method not in ("GET", "HEAD"):
        resp.status_code = 307          # keeps a POST a POST
    return resp


def texts_signup(request):
    """Public contact form. Getting texts is a separate optional choice (and the proof of it for the Twilio registration). Shows nothing private."""
    from django.conf import settings
    from django.shortcuts import render

    from . import branding, estimate_share, text_consent
    b = branding.current(request)
    company = branding.site_title(request)
    ctx = {"name": company, "color": b.primary_color or branding.STOCK_COLOR, "logo": branding._url(b.logo), "demo": getattr(settings, "DEMO_MODE", False),
           "wording": text_consent.wording(company, b.text_sender_name), "sender": (b.text_sender_name or "").strip() if (b.text_sender_name or "").strip().lower() != company.lower() else "", "email": b.company_email, "phone": b.company_phone,
           "form": {"name": "", "phone": "", "email": "", "consent": False}, "error": "", "done": False, "texts": False}
    if request.method == "POST":
        p = request.POST
        ctx["form"] = {"name": p.get("name", ""), "phone": p.get("phone", ""), "email": p.get("email", ""), "consent": bool(p.get("consent"))}
        if p.get("website"):                                 # a hidden box only robots fill in
            ctx["done"] = True
        else:
            try:
                res = text_consent.contact_request(p.get("name"), p.get("email"), p.get("phone"), bool(p.get("consent")), estimate_share.client_ip(request), company, sender=b.text_sender_name)
                ctx["done"], ctx["texts"] = True, res["texts"]
                estimate_share.notify_staff(f"New contact request from {ctx['form']['name'].strip()[:80]}",
                                            f"{ctx['form']['name']} used the contact form.\nEmail: {ctx['form']['email'] or '(none)'}\nPhone: {ctx['form']['phone'] or '(none)'}\n"
                                            f"Agreed to texts: {'yes' if res['texts'] else 'no'}\n\nThey are saved under Customers.")
            except text_consent.SignupError as exc:
                ctx["error"] = str(exc)
    return render(request, "core/texts_signup.html", ctx)


LEGAL_UPDATED = "October 22, 2026"


def _legal(request, page, heading):
    from django.shortcuts import render

    from . import branding
    b = branding.current(request)
    return render(request, "core/legal.html", {"name": branding.site_title(request), "color": b.primary_color or branding.STOCK_COLOR, "page": page, "heading": heading,
                                               "updated": LEGAL_UPDATED, "email": b.company_email, "phone": b.company_phone,
                                               "sender": (b.text_sender_name or "").strip() if (b.text_sender_name or "").strip().lower() != branding.site_title(request).lower() else ""})


def privacy(request):
    """Public privacy policy (Intuit's app setup asks for its address). Says what is kept and how the QuickBooks connection is used."""
    return _legal(request, "privacy", "Privacy policy")


def terms(request):
    """Public terms of use (the end-user agreement Intuit's app setup asks for)."""
    return _legal(request, "terms", "Terms of use")


def two_step_page(request):
    """Turn the optional second sign-in step on or off for the person who is signed in."""
    from . import branding, two_step
    from .models import TwoStep

    u = request.user
    ts = TwoStep.objects.filter(user=u).first()
    ctx = {**admin.site.each_context(request), "title": "Two-step sign-in", "message": "", "error": "", "codes": None, "svg": "", "secret": ""}
    action = request.POST.get("action") if request.method == "POST" else ""

    def need_password():
        if not u.check_password(request.POST.get("password", "")):
            ctx["error"] = "That password is not right."
            return False
        return True

    if action == "start":
        if ts is None or not ts.enabled:
            ts = TwoStep.objects.update_or_create(user=u, defaults={"secret": two_step.new_secret(), "enabled": False, "last_step": 0, "recovery": ""})[0]
    elif action == "confirm" and ts is not None and not ts.enabled:
        step = two_step.matching_step(ts.secret, request.POST.get("code", ""), 0)
        if step:
            codes, stored = two_step.make_recovery()
            ts.enabled, ts.last_step, ts.recovery = True, step, stored
            ts.save()
            ctx["codes"], ctx["message"] = codes, "Two-step sign-in is on."
        else:
            ctx["error"] = "That code was not right. Check the code in your app and try again (it changes every 30 seconds)."
    elif action == "off" and ts is not None and two_step.locked_in(u):
        ctx["error"] = "Your role requires two-step sign-in, so it cannot be switched off. If you lost your phone, ask an owner to reset it."
    elif action == "off" and ts is not None and need_password():
        ts.delete()
        ts = None
        ctx["message"] = "Two-step sign-in is off."
    elif action == "new_codes" and ts is not None and ts.enabled and need_password():
        codes, stored = two_step.make_recovery()
        ts.recovery = stored
        ts.save(update_fields=["recovery"])
        ctx["codes"], ctx["message"] = codes, "New recovery codes made. The old ones no longer work."
    elif action == "cancel" and ts is not None and not ts.enabled:
        ts.delete()
        ts = None

    ctx["on"] = bool(ts and ts.enabled)
    ctx["policy"] = two_step.state(u)
    ctx["required"] = two_step.required_for(u) and two_step.start_date() is not None
    ctx["start"] = two_step.start_date()
    if ts is not None and not ts.enabled:
        issuer = branding.site_title(request)
        ctx["secret"] = ts.secret
        ctx["svg"] = mark_safe(two_step.qr_svg(two_step.uri(u.get_username(), ts.secret, issuer or "Topside")))
    ctx["left"] = two_step.recovery_left(u) if ctx["on"] else 0
    return render(request, "core/two_step.html", ctx)


def error_alerts(request):
    """Shows whether error alerts are set up and sends a test one. Owners and admins only."""
    from django.core.exceptions import PermissionDenied
    from . import alerts, estimates

    u = request.user
    if not (u.is_superuser or u.has_perm("auth.add_user")):
        raise PermissionDenied
    ctx = {**admin.site.each_context(request), "title": "Error alerts", "to": alerts.recipients(), "mail_ready": estimates.email_ready(), "result": "", "ok": None}
    if request.method == "POST":
        try:
            alerts.send_alert("Test alert", f"This is a test from Topside, sent by {u.get_username()}. If you can read it, error alerts will reach this address.")
            ctx["ok"], ctx["result"] = True, "Test alert sent. Check the inbox (and spam) of: " + ", ".join(ctx["to"]) + "."
        except ValueError as exc:
            ctx["ok"], ctx["result"] = False, str(exc)
        except Exception as exc:
            ctx["ok"], ctx["result"] = False, "The test alert could not be sent. " + estimates.mail_error_detail(exc)
    return render(request, "core/error_alerts.html", ctx)


def backup_test(request, name):
    """Owner-only: load a backup inside a transaction that is undone, to prove it can be restored. Changes nothing."""
    from django.contrib import messages
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponseRedirect

    if not backup.can_manage(request):
        raise PermissionDenied
    if request.method != "POST" or not backup.valid_name(name):
        return HttpResponseRedirect(reverse("backups"))
    path = backup.backup_dir() / name
    try:
        r = backup.test_restore(path)
        if r["kind"] == "file":
            messages.success(request, f"Test passed for {name}: the file is readable ({r['records']:,} records in {r['models']} tables). Nothing was changed.")
        else:
            messages.success(request, f"Test passed for {name}: all {r['records']:,} records in {r['models']} kinds loaded and the counts matched. Nothing was changed.")
    except backup.BackupError as e:
        messages.error(request, f"Test FAILED for {name}: {e}")
    return HttpResponseRedirect(reverse("backups"))


def search_page(request):
    """Full search results: every group the person may see, up to 25 each."""
    from django.urls import reverse
    from . import search as gsearch

    q = (request.GET.get("q") or "").strip()[:100]
    allow = gsearch.allowed(request.user)
    found = gsearch.search(q, limit=25, **allow)
    link = {"customers": lambda r: reverse("customer_page", args=[r["id"]]),
            "jobs": lambda r: reverse("job_overview", args=[r["id"]]),
            "estimates": lambda r: reverse("admin:core_estimate_change", args=[r["id"]]),
            "invoices": lambda r: reverse("admin:core_invoice_change", args=[r["id"]]),
            "notes": lambda r: reverse("job_overview", args=[r["job_id"]])}
    labels = [("customers", "Customers"), ("jobs", "Jobs"), ("estimates", "Estimates"), ("invoices", "Invoices"), ("notes", "Notes")]
    groups = [{"label": lab, "rows": [{**r, "url": link[k](r)} for r in found[k]]} for k, lab in labels if allow[k] and found[k]]
    ctx = {**admin.site.each_context(request), "title": "Search", "q": q, "groups": groups,
           "short": 0 < len(q) < gsearch.MIN_CHARS, "total": sum(len(g["rows"]) for g in groups)}
    return render(request, "core/search.html", ctx)


def my_work(request):
    """Your own jobs: where you are the sales rep or the project manager."""
    from django.core.exceptions import PermissionDenied
    from django.shortcuts import redirect
    from . import my_work as mw, myday

    u = request.user
    emp = myday.employee_for(u)
    may = lambda m: u.has_perm(f"core.view_{m}") or u.has_perm(f"core.change_{m}")  # noqa: E731
    if not may("job"):
        if emp:
            return redirect("myday")
        raise PermissionDenied
    data = mw.build(emp, schedule=may("scheduleentry"), estimates_on=may("estimate"), money=may("invoice")) if emp else None
    ctx = {**admin.site.each_context(request), "title": "My work", "emp": emp, "d": data, "may_estimates": may("estimate"),
           "may_estimate_change": u.has_perm("core.change_estimate"), "may_job": True}
    if emp:
        from . import tasks as tasks_mod
        ctx["task_counts"] = tasks_mod.counts_for(emp)
    return render(request, "core/my_work.html", ctx)


# --------------------------------------------------------------------------
# Weather watch: at-risk visits, move to a dry day, text the customer
# --------------------------------------------------------------------------
def _may_weather(user):
    return user.has_perm("core.change_scheduleentry") and user.has_perm("core.add_scheduleentry")


def weather_page(request):
    from django.core.exceptions import PermissionDenied

    if not _may_weather(request.user):
        raise PermissionDenied
    context = {
        **admin.site.each_context(request),
        "title": "Weather watch",
        "days": weather_plan.at_risk(),
        "has_forecast": bool(weather.forecast()),
        "configured": sms.configured(),
        "action_url": reverse("weather_action"),
        "schedule_url": reverse("schedule_board"),
    }
    return render(request, "core/weather_watch.html", context)


def weather_action(request):
    """Form post from the Weather page: move one visit to a dry day, rain it out, or just text the customer."""
    from django.contrib import messages
    from django.core.exceptions import PermissionDenied

    if request.method != "POST":
        return HttpResponseRedirect(reverse("weather_watch"))
    if not _may_weather(request.user):
        raise PermissionDenied
    back = HttpResponseRedirect(reverse("weather_watch"))
    try:
        entry_id = int(request.POST.get("entry", ""))
        day = date.fromisoformat(request.POST.get("day", ""))
        act = request.POST.get("act", "")
        entry = ScheduleEntry.objects.select_related("job__primary_contact", "job__site").get(pk=entry_id)
    except (ValueError, ScheduleEntry.DoesNotExist):
        messages.error(request, "That visit was not found. The page has been refreshed.")
        return back
    model_admin = admin.site._registry[ScheduleEntry]
    want_text = request.POST.get("text") == "1"
    try:
        if act == "move":
            new_day = date.fromisoformat(request.POST.get("new_day", ""))
            new_entry, result, warns = weather_plan.move_to(entry_id, day, new_day)
            for e in result["changed"]:
                model_admin.log_change(request, e, f"Weather watch: rained out {day.isoformat()}.")
            model_admin.log_addition(request, new_entry, f"Weather watch: moved from {day.isoformat()} to {new_day.isoformat()}.")
            note = f"Moved {new_entry.get_kind_display().lower()} for {entry.job.primary_contact.name} to {new_day:%a} {new_day.month}/{new_day.day}."
            if want_text:
                try:
                    weather_plan.send_text(new_entry, weather_plan.moved_message(new_entry, day, new_day))
                    note += " Customer texted."
                except weather_plan.WeatherPlanError as exc:
                    messages.warning(request, f"Moved, but the customer was not texted: {exc}")
            messages.success(request, note)
            for w in warns:
                messages.warning(request, str(w))
        elif act == "rain":
            result = moves.rain_out(day, [entry_id])
            for e in result["changed"]:
                model_admin.log_change(request, e, f"Weather watch: rained out {day.isoformat()}.")
            for e in result["created"]:
                model_admin.log_addition(request, e, f"Created by Weather watch when rain split a visit on {day.isoformat()}.")
            messages.success(request, f"Rained out {entry.get_kind_display().lower()} for {entry.job.primary_contact.name}. Reschedule it from the schedule board.")
        elif act == "text":
            number = weather_plan.send_text(entry, weather_plan.heads_up_message(entry, day))
            model_admin.log_change(request, entry, "Weather watch: texted the customer a weather heads-up.")
            messages.success(request, f"Heads-up texted to {number}.")
        else:
            messages.error(request, "That button was not understood.")
    except (weather_plan.WeatherPlanError, moves.MoveError, ValueError) as exc:
        messages.error(request, str(exc) or "That date was not understood.")
    return back
