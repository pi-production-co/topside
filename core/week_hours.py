"""Schedule: one week by the hour (r195). Seven days across, hours down the side, for ONE person or crew; tick up to three to compare
(each day then splits into narrow columns, one per person). Read-only like the day view: click a visit for the side panel, click an
empty time to add. Pure data layer; the page is core/templates/core/schedule_week_hours.html and the view is views.schedule_week_hours."""
from datetime import datetime, time, timedelta

from django.utils import timezone

from . import schedule as sched
from .models import Employee

MAX_LANES = 3
FIRST_HOUR, LAST_HOUR = 6, 20          # the visible window grows when a visit starts earlier or ends later


def choices_for(start, mode):
    """Every person (or crew) that can be picked: [(key, label, group)]."""
    return sched.build_board(start, days=7, mode=mode).choices


def default_pick(choices, user, mode):
    """With nothing picked: the signed-in person's own lane (people view) when they have one, else the first lane in the list."""
    keys = [c[0] for c in choices]
    emp = Employee.objects.filter(user=user).first() if getattr(user, "pk", None) else None
    if emp and mode == sched.PEOPLE and f"emp:{emp.pk}" in keys:
        return [f"emp:{emp.pk}"]
    return keys[:1]


def build(start, mode, picked, user=None):
    """Returns the data for the page. `picked` is a list of lane keys from the address (any length; cut to MAX_LANES, unknown keys dropped)."""
    mode = mode if mode in (sched.PEOPLE, sched.CREWS) else sched.PEOPLE
    start = sched.snap_to_monday(start)
    choices = choices_for(start, mode)
    known = {c[0] for c in choices}
    keys = []
    for k in picked:
        if k in known and k not in keys:
            keys.append(k)
    keys = keys[:MAX_LANES] or default_pick(choices, user, mode)
    if not keys:
        return {"start": start, "mode": mode, "choices": choices, "picked": [], "days": [], "hours": [], "lanes": [], "has_blocks": False, "rows_px": 0, "hour_count": 0, "first_hour": FIRST_HOUR}
    board = sched.build_board(start, days=7, mode=mode, only=set(keys))
    lane_by_key = {lane.key: lane for lane in board.lanes}
    lanes = [lane_by_key[k] for k in keys if k in lane_by_key]
    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    lo, hi, days = FIRST_HOUR, LAST_HOUR, []
    for i in range(7):
        d = start + timedelta(days=i)
        d0 = timezone.make_aware(datetime.combine(d, time.min), tz)
        d1 = d0 + timedelta(days=1)
        cols = []
        for lane in lanes:
            col = {"key": lane.key, "label": lane.label, "blocks": []}
            for bar in lane.bars:
                e = bar.entry
                if not (e.starts_at < d1 and e.ends_at > d0):
                    continue
                s_loc = max(timezone.localtime(e.starts_at), timezone.localtime(d0))
                e_loc = min(timezone.localtime(e.ends_at), timezone.localtime(d1))
                s_min = s_loc.hour * 60 + s_loc.minute
                e_min = 24 * 60 if e_loc >= timezone.localtime(d1) else e_loc.hour * 60 + e_loc.minute
                lo, hi = min(lo, s_min // 60), max(hi, -(-e_min // 60))
                col["blocks"].append({"bar": bar, "entry": e, "s": s_min, "e": max(e_min, s_min + 20)})
            cols.append(col)
        days.append({"date": d, "iso": d.isoformat(), "is_today": d == today, "is_weekend": d.weekday() >= 5, "cols": cols})
    hi = min(hi, 24)
    span = (hi - lo) * 60
    has_blocks = False
    for day in days:
        for col in day["cols"]:
            for b in col["blocks"]:
                has_blocks = True
                b["top"] = round((b["s"] - lo * 60) * 100 / span, 3)
                b["height"] = round((min(b["e"], hi * 60) - b["s"]) * 100 / span, 3)
    hours = [{"label": datetime(2000, 1, 1, h % 24).strftime("%I %p").lstrip("0").lower(), "top": round((h - lo) * 100 / (hi - lo), 3)} for h in range(lo, hi)]
    return {"start": start, "mode": mode, "choices": choices, "picked": keys, "lanes": lanes, "days": days, "hours": hours, "has_blocks": has_blocks,
            "rows_px": (hi - lo) * 44, "hour_count": hi - lo, "first_hour": lo, "board": board}
