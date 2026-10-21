"""
Project timeline (r171): the phases of a larger job, and the numbers behind the Gantt chart.

Dates are working days (Monday to Friday). A phase is *late* when its last day has passed and it is not finished, and *behind* when
its first day has passed and nothing has been done. No HTML in here, so it can be unit-tested.
"""
from datetime import date, timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from . import photos
from .models import Job, JobPhase, PhaseTemplate, PhaseTemplateItem

MAX_PHASES = 60
CLOSED_STAGES = ("lost",)


class PhaseError(Exception):
    """A change that is not allowed. The message is shown as-is."""


def may_view(user, job=None):
    if user.has_perm("core.view_job") or user.has_perm("core.change_job"):
        return True
    return bool(job is not None and photos.works_on(user, job))       # crews see the timeline of a job they are on, read-only


def may_edit(user):
    return user.has_perm("core.change_job") and (user.has_perm("core.add_jobphase") or user.has_perm("core.change_jobphase"))


# ---- working days -----------------------------------------------------------------------
def workday(d):
    """The same day, or the next Monday when it falls on a weekend."""
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def add_workdays(d, n):
    """Move n working days forward (or back, when n is negative) from a day."""
    step = 1 if n >= 0 else -1
    left = abs(n)
    while left:
        d += timedelta(days=step)
        if d.weekday() < 5:
            left -= 1
    return d


def count_workdays(a, b):
    """Working days from a to b, both ends counted (a == b on a weekday is 1). Negative when b is before a."""
    if b < a:
        return -count_workdays(b, a)
    n, d = 0, a
    while d <= b:
        n += d.weekday() < 5
        d += timedelta(days=1)
    return n


# ---- making phases ----------------------------------------------------------------------
def _clean_name(name):
    name = " ".join((name or "").split())[:120]
    if not name:
        raise PhaseError("Give the phase a name.")
    return name


def _next_sort(job):
    last = job.phases.order_by("-sort_order").values_list("sort_order", flat=True).first()
    return (last or 0) + 1


def add_phase(job, name, start_on, end_on, milestone=False, notes=""):
    if job.phases.count() >= MAX_PHASES:
        raise PhaseError(f"A timeline holds up to {MAX_PHASES} phases.")
    if milestone:
        end_on = start_on
    if start_on is None or end_on is None:
        raise PhaseError("Give the first and last day.")
    if end_on < start_on:
        raise PhaseError("The last day cannot be before the first day.")
    return JobPhase.objects.create(job=job, name=_clean_name(name), start_on=start_on, end_on=end_on, milestone=bool(milestone),
                                   notes=" ".join((notes or "").split())[:300], sort_order=_next_sort(job))


@transaction.atomic
def apply_template(job, template, start_on, skip_weekends=True):
    """Lay the template's phases out one after another from start_on. Returns the phases made."""
    if not template.active:
        raise PhaseError("That template is switched off.")
    items = list(template.items.all())
    if not items:
        raise PhaseError("That template has no phases yet. Add some under Setup > Phase templates.")
    if job.phases.count() + len(items) > MAX_PHASES:
        raise PhaseError(f"That would pass {MAX_PHASES} phases on one timeline.")
    if start_on is None:
        raise PhaseError("Pick the day the work starts.")
    step = (lambda d, n: add_workdays(d, n)) if skip_weekends else (lambda d, n: d + timedelta(days=n))
    first = workday(start_on) if skip_weekends else start_on
    made, prev_end, sort = [], None, _next_sort(job)
    for n, it in enumerate(items):
        if it.milestone:
            start = first if prev_end is None else step(prev_end, it.lag_days)
            end = start
        else:
            start = first if prev_end is None else step(prev_end, 1 + it.lag_days)
            end = step(start, max(it.days, 1) - 1)
        made.append(JobPhase.objects.create(job=job, name=it.name, start_on=start, end_on=end, milestone=it.milestone, sort_order=sort + n, from_item=it))
        prev_end = end
    return made


def save_phase(phase, name, start_on, end_on, percent, notes="", today=None):
    name = _clean_name(name)
    if start_on is None or end_on is None:
        raise PhaseError("Give the first and last day.")
    if phase.milestone:
        end_on = start_on
    if end_on < start_on:
        raise PhaseError("The last day cannot be before the first day.")
    phase.name, phase.start_on, phase.end_on = name, start_on, end_on
    phase.notes = " ".join((notes or "").split())[:300]
    set_percent(phase, percent, today, save=False)
    phase.save()
    return phase


def set_percent(phase, percent, today=None, save=True):
    """Set how far along it is. The first progress stamps the real start day; 100 stamps the real finish; going back clears the finish."""
    today = today or timezone.localdate()
    try:
        percent = int(percent)
    except (TypeError, ValueError):
        raise PhaseError("Percent must be a whole number from 0 to 100.")
    if not 0 <= percent <= 100:
        raise PhaseError("Percent must be a whole number from 0 to 100.")
    phase.percent = percent
    if percent > 0 and not phase.actual_start:
        phase.actual_start = today
    if percent == 0:
        phase.actual_start = None
    phase.actual_end = (phase.actual_end or today) if percent == 100 else None
    if save:
        phase.save(update_fields=["percent", "actual_start", "actual_end", "updated_at"])
    return phase


@transaction.atomic
def push(phase, workdays):
    """Move this phase and every phase that starts on or after it by N working days (negative = earlier). Finished phases stay put."""
    if not workdays:
        raise PhaseError("Say how many working days to move it.")
    moved = 0
    for p in phase.job.phases.filter(start_on__gte=phase.start_on).exclude(percent=100).order_by("start_on", "sort_order", "id"):
        p.start_on, p.end_on = add_workdays(p.start_on, workdays), add_workdays(p.end_on, workdays)
        p.save(update_fields=["start_on", "end_on", "updated_at"])
        moved += 1
    return moved


# ---- reading ----------------------------------------------------------------------------
def status(p, today):
    """done | late | behind | active | upcoming"""
    if p.percent >= 100:
        return "done"
    if p.end_on < today:
        return "late"
    if p.start_on < today and p.percent == 0:
        return "behind"
    if p.percent > 0 or p.start_on <= today <= p.end_on:
        return "active"
    return "upcoming"


def days_late(p, today):
    return max((today - p.end_on).days, 0) if p.percent < 100 else 0


def weighted_percent(phases):
    """Overall progress, each phase weighted by its length in days. Milestones count as one day."""
    total = sum(max((p.end_on - p.start_on).days + 1, 1) for p in phases)
    if not total:
        return None
    return round(sum(max((p.end_on - p.start_on).days + 1, 1) * min(p.percent, 100) for p in phases) / total)


def span(phases):
    """(first day, last day) over planned and actual dates."""
    days = [d for p in phases for d in (p.start_on, p.end_on, p.actual_start, p.actual_end) if d]
    return (min(days), max(days)) if days else (None, None)


def _axis(first, last, today, open_work):
    """Pad the range so bars do not touch the edges, snap to whole weeks, and include today when work is still open."""
    lo = first - timedelta(days=2)
    hi = last + timedelta(days=2)
    if open_work:
        lo, hi = min(lo, today - timedelta(days=2)), max(hi, today + timedelta(days=2))
    lo -= timedelta(days=lo.weekday())                              # back to Monday
    hi += timedelta(days=(6 - hi.weekday()))                        # on to Sunday
    return lo, hi


def chart(phases, today=None, axis=None):
    """
    Everything a Gantt needs as plain numbers (percent of the chart width), so the page only draws:
    {'start','end','days','weeks':[{label,left,width,month}], 'today': pct or None, 'rows':[...], 'percent', 'late', 'behind'}.
    """
    today = today or timezone.localdate()
    phases = list(phases)
    if not phases:
        return {"rows": [], "weeks": [], "today": None, "percent": None, "late": 0, "behind": 0, "start": None, "end": None, "days": 0}
    first, last = span(phases)
    open_work = any(p.percent < 100 for p in phases)
    lo, hi = axis or _axis(first, last, today, open_work)
    total = (hi - lo).days + 1
    pct = lambda d: round(100 * (d - lo).days / total, 3)           # noqa: E731
    wid = lambda a, b: round(100 * ((b - a).days + 1) / total, 3)   # noqa: E731
    weeks, d = [], lo
    while d <= hi:
        weeks.append({"label": f"{d:%b} {d.day}", "left": pct(d), "width": round(700 / total, 3), "month": d.day <= 7})
        d += timedelta(days=7)
    rows = []
    for p in phases:
        st = status(p, today)
        row = {"phase": p, "status": st, "left": pct(p.start_on), "width": max(wid(p.start_on, p.end_on), round(100 / total, 3)), "late_days": days_late(p, today),
               "workdays": count_workdays(p.start_on, p.end_on), "actual": None}
        if p.actual_start:
            end = p.actual_end or min(today, hi)
            end = max(end, p.actual_start)
            row["actual"] = {"left": pct(p.actual_start), "width": wid(p.actual_start, end)}
        rows.append(row)
    return {"start": lo, "end": hi, "days": total, "weeks": weeks, "today": pct(today) if lo <= today <= hi else None, "rows": rows,
            "percent": weighted_percent(phases), "late": sum(r["status"] == "late" for r in rows), "behind": sum(r["status"] == "behind" for r in rows)}


def summary(job, today=None):
    """For the job page card: counts, overall progress, what is in progress now and what is next. None when the job has no timeline."""
    today = today or timezone.localdate()
    phases = list(job.phases.all())
    if not phases:
        return None
    st = [(p, status(p, today)) for p in phases]
    now = [p for p, s in st if s in ("active", "late", "behind")]
    nxt = sorted([p for p, s in st if s == "upcoming"], key=lambda p: p.start_on)
    first, last = span(phases)
    return {"count": len(phases), "done": sum(s == "done" for _, s in st), "late": sum(s == "late" for _, s in st), "behind": sum(s == "behind" for _, s in st),
            "percent": weighted_percent(phases), "now": now[:3], "next": nxt[0] if nxt else None, "first": first, "last": last}


def flags_bulk(job_ids, today=None):
    """{job_id: [sentences]} for open jobs with a phase past its last day or not started on time."""
    today = today or timezone.localdate()
    out = {}
    q = JobPhase.objects.filter(job_id__in=list(job_ids), percent__lt=100).filter(Q(end_on__lt=today) | Q(start_on__lt=today, percent=0)).order_by("end_on")
    for p in q:
        if p.end_on < today:
            n = (today - p.end_on).days
            out.setdefault(p.job_id, []).append(f"Phase \"{p.name}\" ended {n} day{'s' if n != 1 else ''} ago and is {p.percent}% done")
        else:
            out.setdefault(p.job_id, []).append(f"Phase \"{p.name}\" should have started {p.start_on:%b} {p.start_on.day} and has no progress")
    return out


def job_flags(job, today=None):
    return flags_bulk([job.pk], today).get(job.pk, [])


def attention_counts(today=None):
    """(jobs with a phase behind schedule, names)."""
    today = today or timezone.localdate()
    ids = set(flags_bulk(Job.objects.exclude(stage__key__in=CLOSED_STAGES + ("paid", "warranty")).filter(phases__isnull=False).values_list("pk", flat=True), today))
    names = sorted(Job.objects.filter(pk__in=ids).values_list("primary_contact__name", flat=True))
    return len(ids), names


def jobs_with_phases(job_type="commercial", show_finished=False, today=None):
    """For the all-jobs Gantt: [(job, phases)] ordered by the first planned day."""
    today = today or timezone.localdate()
    jobs = Job.objects.filter(phases__isnull=False).select_related("primary_contact", "site", "stage").distinct()
    if job_type in dict(Job.JobType.choices):
        jobs = jobs.filter(job_type=job_type)
    out = []
    for j in jobs.prefetch_related("phases"):
        ph = sorted(j.phases.all(), key=lambda p: (p.start_on, p.sort_order, p.id))
        if not show_finished and all(p.percent >= 100 for p in ph) and j.stage.key in ("paid", "warranty", "lost", "complete", "invoiced"):
            continue
        out.append((j, ph))
    out.sort(key=lambda t: (t[1][0].start_on, t[0].pk))
    return out
