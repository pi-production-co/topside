"""An at-a-glance 'when is there room?' strip for the customer page and the job page (r195).

For the person or crew this job normally uses (the crew or first person on its latest visit), the next 10 days as small tiles:
open / partly booked / full, with a warning on a day where that lane is already double-booked. With nobody to go by, it
shows the whole company's visit count per day instead. Each tile opens the new-visit form for that day (with the lane filled in).
Pure data layer; the card is core/templates/core/_availability.html."""
from datetime import timedelta
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone

from . import schedule as sched
from .models import ScheduleEntry

DAYS = 10
WORK_START, WORK_END = 8, 17            # the working window that "booked" is measured against
PARTLY, FULL = 60, 360                  # booked minutes in that window: from PARTLY it is "partly booked", from FULL "full"
DEAD = {ScheduleEntry.Status.CANCELLED, ScheduleEntry.Status.RAINED_OUT, ScheduleEntry.Status.DONE}


def lane_for_job(job):
    """(lane_key, label, add_params) for the crew or person on the job's latest visit, or None."""
    entry = (ScheduleEntry.objects.filter(job=job).exclude(status__in=[ScheduleEntry.Status.CANCELLED]).select_related("assigned_crew")
             .prefetch_related("employees").order_by("-starts_at").first())
    if not entry:
        return None
    if entry.assigned_crew_id:
        return f"crew:{entry.assigned_crew_id}", entry.assigned_crew.name, {"assigned_crew": entry.assigned_crew_id}
    emp = next(iter(entry.employees.all()), None)
    if emp:
        return f"emp:{emp.pk}", emp.name, {"employees": emp.pk}
    return None


def _minutes_in_window(entry, day):
    tz = timezone.get_current_timezone()
    from datetime import datetime, time
    w0 = timezone.make_aware(datetime.combine(day, time(WORK_START)), tz)
    w1 = timezone.make_aware(datetime.combine(day, time(WORK_END)), tz)
    s, e = max(entry.starts_at, w0), min(entry.ends_at, w1)
    return max(int((e - s).total_seconds() // 60), 0)


def build(job=None, jobs=(), today=None):
    """Returns {'lane': label or '', 'tiles': [...], 'mode': 'lane'|'company', 'week_url': ...}. `job` picks the lane; `jobs` (a customer's jobs)
    is used when there is no single job: the lane of the one with the latest visit, else the company view."""
    today = today or timezone.localdate()
    picked = lane_for_job(job) if job else None
    if not picked and not job:
        for j in jobs:
            picked = lane_for_job(j)
            if picked:
                break
    start = today
    end = today + timedelta(days=DAYS)
    tz = timezone.get_current_timezone()
    from datetime import datetime, time
    r0 = timezone.make_aware(datetime.combine(start, time.min), tz)
    r1 = timezone.make_aware(datetime.combine(end, time.min), tz)
    conflict_days = set()
    if picked:
        board = sched.build_board(sched.snap_to_monday(start), days=21, mode=sched.CREWS if picked[0].startswith("crew:") else sched.PEOPLE, only={picked[0]})
        lane = next((x for x in board.lanes if x.key == picked[0]), None)
        entries = [b.entry for b in (lane.bars if lane else [])]
        for b in (lane.bars if lane else []):
            if b.conflict:
                for i in range((b.last - b.first).days + 1 if b.first and b.last else 1):
                    conflict_days.add((b.first or b.start_local.date()) + timedelta(days=i))
    else:
        entries = list(ScheduleEntry.objects.filter(starts_at__lt=r1, ends_at__gt=r0).exclude(status__in=DEAD))
    entries = [e for e in entries if e.starts_at < r1 and e.ends_at > r0 and e.status not in DEAD]
    tiles = []
    for i in range(DAYS):
        d = start + timedelta(days=i)
        d0 = timezone.make_aware(datetime.combine(d, time.min), tz)
        d1 = d0 + timedelta(days=1)
        todays = [e for e in entries if e.starts_at < d1 and e.ends_at > d0]
        booked = sum(_minutes_in_window(e, d) for e in todays)
        if picked:
            state = "full" if booked >= FULL else "partly" if booked >= PARTLY or todays else "open"
        else:
            state = "open" if not todays else "partly"
        word = {"open": "Open", "partly": "Partly booked", "full": "Full"}[state]
        if not picked:
            word = f"{len(todays)} visit{'s' if len(todays) != 1 else ''} booked" if todays else "No visits booked"
        tiles.append({"date": d, "iso": d.isoformat(), "state": state, "conflict": d in conflict_days, "count": len(todays), "booked_hours": round(booked / 60, 1),
                      "weekend": d.weekday() >= 5, "today": d == today,
                      "title": f"{d:%A %b} {d.day}: {word}" + (" - double-booked" if d in conflict_days else "")})
    out = {"mode": "lane" if picked else "company", "lane": picked[1] if picked else "", "lane_key": picked[0] if picked else "", "tiles": tiles,
           "params": dict(picked[2]) if picked else {}}
    out["week_url"] = reverse("schedule_week_hours") + "?" + urlencode(
        [("date", today.isoformat()), ("mode", sched.CREWS if picked and picked[0].startswith("crew:") else sched.PEOPLE)] + ([("lane", picked[0])] if picked else []))
    return out


def tile_urls(card, job=None, contact=None, add_url="", pick_url=""):
    """Give each tile its address: the new-visit form for the job (lane filled in) or, with several jobs, the find-the-job page."""
    for t in card["tiles"]:
        q = {"day": t["iso"], "at": "08:00", **card["params"]}
        if job is not None and add_url:
            t["url"] = add_url + "?" + urlencode({"job": job.pk, **q})
        elif pick_url:
            t["url"] = pick_url + "?" + urlencode({"q": contact.name if contact else "", **q})
        else:
            t["url"] = ""
    return card
