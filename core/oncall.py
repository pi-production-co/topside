"""The on-call roster (r261): who covers after-hours emergencies each week, Monday through Sunday.

Usually one estimator and two service techs, and the pattern rotates week to week. Staff type each week in, or fill many weeks in turn
from an ordered list of estimators and an ordered list of techs (two techs a week). Filling never overwrites a week that is already set.
Pure Python plus the ORM (no HTML).
"""
from datetime import timedelta

from django.utils import timezone

from .models import Employee, OnCallWeek


def monday(d):
    return d - timedelta(days=d.weekday())


def _view(w):
    techs = list(w.techs.all().order_by("name"))
    return {"week": w.week_start, "end": w.week_start + timedelta(days=6), "estimator": w.estimator, "techs": techs, "note": w.note,
            "empty": not w.estimator_id and not techs}


def for_date(d):
    """Who is on call on this date: {'week','end','estimator','techs','note'} or None when nobody is set for that week."""
    w = OnCallWeek.objects.select_related("estimator").prefetch_related("techs").filter(week_start=monday(d)).first()
    if not w:
        return None
    v = _view(w)
    return None if v["empty"] else v


def for_days(days):
    """One entry per distinct week covering these dates (what the schedule board shows above the lanes)."""
    out, seen = [], set()
    for d in days:
        m = monday(d)
        if m in seen:
            continue
        seen.add(m)
        v = for_date(d)
        if v:
            out.append(v)
    return out


def rows(start, count):
    """`count` weeks from this Monday on, each with its saved entry (or a blank one)."""
    saved = {w.week_start: w for w in OnCallWeek.objects.select_related("estimator").prefetch_related("techs").filter(week_start__gte=start, week_start__lt=start + timedelta(weeks=count))}
    out = []
    for i in range(count):
        m = start + timedelta(weeks=i)
        w = saved.get(m)
        v = _view(w) if w else {"week": m, "end": m + timedelta(days=6), "estimator": None, "techs": [], "note": "", "empty": True}
        v["this_week"] = m == monday(timezone.localdate())
        out.append(v)
    return out


def save_week(week, estimator, techs, note=""):
    """Set one week. Blank everything deletes the row."""
    week = monday(week)
    techs = [t for t in dict.fromkeys(techs) if t]
    if not estimator and not techs and not note:
        OnCallWeek.objects.filter(week_start=week).delete()
        return None
    w, _ = OnCallWeek.objects.get_or_create(week_start=week)
    w.estimator, w.note = estimator, (note or "")[:200]
    w.save()
    w.techs.set(techs[:4])
    return w


def fill_in_turn(start, weeks, estimators, techs, replace=False):
    """Fill `weeks` weeks from the Monday of `start`: estimators one per week in order, techs two per week in order, both starting over when the lists
    run out. Weeks that already have someone are left alone unless replace=True. Returns how many weeks were written."""
    start = monday(start)
    weeks = max(0, min(int(weeks), 52))
    estimators, techs = [e for e in estimators if e], [t for t in techs if t]
    if not estimators and not techs:
        raise ValueError("Pick at least one estimator or tech to rotate through.")
    done = 0
    for k in range(weeks):
        m = start + timedelta(weeks=k)
        if not replace and any(not v["empty"] for v in [_view(w) for w in OnCallWeek.objects.filter(week_start=m)]):
            continue
        est = estimators[k % len(estimators)] if estimators else None
        pair = []
        if techs:
            pair = [techs[(2 * k) % len(techs)], techs[(2 * k + 1) % len(techs)]]
        save_week(m, est, pair)
        done += 1
    return done


def people():
    """Active employees to pick from, estimators first (sales, project managers, owners)."""
    first = {"sales": 0, "pm": 1, "owner": 2}
    return sorted(Employee.objects.filter(active=True), key=lambda e: (first.get(e.role, 9), e.name.lower()))


def words(v):
    """'Pat Lee (estimator) with Sam Roe and Lou Kim' for banners."""
    names = [t.name for t in v["techs"]]
    parts = []
    if v["estimator"]:
        parts.append(f"{v['estimator'].name} (estimator)")
    if names:
        parts.append(" and ".join(names) + (" (service)" if len(names) == 1 else " (service)"))
    return "; ".join(parts)
