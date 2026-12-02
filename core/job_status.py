"""
Project-management view of a job (r168): is it waiting on something, is it stuck, how far along is it, and what is its timeline.

A "hold" (JobHold) records why a job is paused (customer, insurance, permit, materials ...), who set it, and when it is expected to clear.
Health is worked out from what is already known: the hold, how long the job has sat in its stage, overdue tasks and late material
deliveries. No HTML in here, so it can be unit-tested.
"""
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from . import deliveries, phases
from .models import Estimate, Job, JobHold, JobStageHistory, MaterialOrder, ScheduleEntry, StageDefinition, Task

STALE_DAYS = 14                      # same as the pipeline board's "stuck" age
CLOSED_KEYS = {"paid", "warranty", "lost", "closed_out"}
LONG_HOLD_DAYS = 10                  # a hold with no expected date this old is flagged as forgotten
DONE_VISIT = {"done"}
DEAD_VISIT = {"cancelled", "rained_out"}


class HoldError(Exception):
    """A change that is not allowed. The message is shown as-is."""


def may_change(user):
    return user.has_perm("core.change_job")


# ---- holds -------------------------------------------------------------------------
def active_hold(job):
    return JobHold.objects.filter(job=job, cleared_at__isnull=True).select_related("started_by").first()


def _finish_follow_up_task(task, user=None):
    if task.done_at is None:
        task.done_at = timezone.now()
        task.done_by = user if getattr(user, "pk", None) else None
        task.save(update_fields=["done_at", "done_by", "updated_at"])


def _sync_follow_up(hold, user=None):
    """Keep this hold's linked Task (if any) matching its follow-up owner/date: one open task per active hold."""
    if not (hold.follow_up_owner_id and hold.follow_up_on):
        if hold.follow_up_task_id:
            _finish_follow_up_task(hold.follow_up_task, user)
        return
    label = hold.get_reason_display().split(" (")[0]
    title = f"Follow up: {hold.job.job_number or hold.job} waiting on {label.lower()}"
    if hold.follow_up_task_id:
        t = hold.follow_up_task
        changed = t.assigned_to_id != hold.follow_up_owner_id or t.due_on != hold.follow_up_on
        t.assigned_to, t.due_on, t.job, t.title = hold.follow_up_owner, hold.follow_up_on, hold.job, title
        if changed and t.done_at is not None:
            t.done_at, t.done_by = None, None
        t.save()
    else:
        t = Task.objects.create(job=hold.job, assigned_to=hold.follow_up_owner, due_on=hold.follow_up_on, title=title,
                                 created_by=user if getattr(user, "pk", None) else None)
        hold.follow_up_task = t
        hold.save(update_fields=["follow_up_task"])


def place_hold(job, reason, note="", expected_on=None, user=None, *, follow_up_owner=None, follow_up_on=None):
    """Mark the job as waiting. If it already is waiting, the open hold is updated rather than a second one added.
    follow_up_owner/follow_up_on are a separate "someone should check back" reminder: optional, independent of expected_on."""
    if reason not in JobHold.Reason.values:
        raise HoldError("Pick what the job is waiting on.")
    note = " ".join((note or "").split())[:300]
    cur = active_hold(job)
    if cur:
        cur.reason, cur.note, cur.expected_on = reason, note, expected_on
        cur.follow_up_owner, cur.follow_up_on = follow_up_owner, follow_up_on
        cur.save(update_fields=["reason", "note", "expected_on", "follow_up_owner", "follow_up_on"])
    else:
        cur = JobHold.objects.create(job=job, reason=reason, note=note, expected_on=expected_on, started_by=user if getattr(user, "pk", None) else None,
                                      follow_up_owner=follow_up_owner, follow_up_on=follow_up_on)
    _sync_follow_up(cur, user)
    return cur


def clear_hold(job, user=None):
    cur = active_hold(job)
    if not cur:
        raise HoldError("This job is not marked as waiting on anything.")
    cur.cleared_at = timezone.now()
    cur.cleared_by = user if getattr(user, "pk", None) else None
    cur.save(update_fields=["cleared_at", "cleared_by"])
    if cur.follow_up_task_id:
        _finish_follow_up_task(cur.follow_up_task, user)        # clearing the hold takes its reminder off open work, but keeps the task as history
    return cur


def parse_date(raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    from datetime import date
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise HoldError("That date doesn't look right. Use the date picker or year-month-day.")


def hold_view(hold, today=None):
    """A hold as plain values for a template or JSON."""
    today = today or timezone.localdate()
    days = max((today - timezone.localtime(hold.started_at).date()).days, 0)
    late = bool(hold.expected_on and hold.expected_on < today)
    forgotten = not hold.expected_on and days >= LONG_HOLD_DAYS
    follow_up_late = bool(hold.follow_up_on and hold.follow_up_on < today and not hold.cleared_at)
    return {"id": hold.pk, "reason": hold.reason, "label": hold.get_reason_display().split(" (")[0], "note": hold.note, "expected_on": hold.expected_on,
            "days": days, "late": late, "forgotten": forgotten,
            "follow_up_owner": hold.follow_up_owner, "follow_up_on": hold.follow_up_on, "follow_up_late": follow_up_late,
            "text": f"Waiting on {hold.get_reason_display().split(' (')[0].lower()}" + (f": {hold.note}" if hold.note else "")}


# ---- stage age and progress -----------------------------------------------------------
def days_in_stage(job, today=None):
    today = today or timezone.localdate()
    last = job.stage_history.filter(to_stage=job.stage_id).order_by("-changed_at").first()
    since = last.changed_at if last else job.created_at
    return max((today - timezone.localtime(since).date()).days, 0)


def _track_stages(job):
    """The stages that apply to this job, in board order (the lost stage is not counted)."""
    return [s for s in StageDefinition.objects.exclude(key="lost") if s.applies_to in ("both", job.track)]


def stage_position(job):
    """(1-based position, count) of the job's stage among the stages that apply to it (the lost stage is not counted)."""
    ids = [s.pk for s in _track_stages(job)]
    return (ids.index(job.stage_id) + 1 if job.stage_id in ids else 0), len(ids)


def stage_steps(job):
    """v2 (r386): the job page's progress strip. Each stage that applies, marked done, now or ahead. Empty when the job is in a stage
    outside the list (lost), so the page shows no strip rather than a wrong one."""
    stages = _track_stages(job)
    ids = [s.pk for s in stages]
    if job.stage_id not in ids:
        return []
    at = ids.index(job.stage_id)
    return [{"label": s.label, "state": "done" if i < at else "now" if i == at else "ahead"} for i, s in enumerate(stages)]


def task_progress(job):
    t = job.tasks.aggregate(total=Count("id"), done=Count("id", filter=Q(done_at__isnull=False)))
    pct = round(100 * t["done"] / t["total"]) if t["total"] else None
    return {"total": t["total"], "done": t["done"], "pct": pct}


# ---- health ---------------------------------------------------------------------------
def health(job, today=None, *, hold=None, days=None, late_tasks=None, mat_flags=None, phase_flags=None):
    """
    {'state': 'waiting' | 'stalled' | 'late' | 'ok' | 'closed', 'reasons': [plain sentences]}.
    Callers that already have the pieces (the pipeline board does it for many jobs at once) can pass them in.
    """
    today = today or timezone.localdate()
    if job.stage.key in CLOSED_KEYS:
        return {"state": "closed", "reasons": []}
    hold = active_hold(job) if hold is None else (hold or None)
    days = days if days is not None else days_in_stage(job, today)
    if late_tasks is None:
        late_tasks = job.tasks.filter(done_at__isnull=True, due_on__lt=today).count()
    if mat_flags is None:
        mat_flags = deliveries.job_flags(job, today)
    if phase_flags is None:
        phase_flags = phases.job_flags(job, today)
    reasons = []
    if hold:
        v = hold_view(hold, today)
        reasons.append(v["text"] + (f" (expected {v['expected_on']:%b} {v['expected_on'].day}, now past)" if v["late"] else ""))
        if v["forgotten"]:
            reasons.append(f"No expected date, and it has been waiting {v['days']} days")
    if days >= STALE_DAYS and not hold:
        reasons.append(f"{days} days in {job.stage.label} with no stage change")
    if late_tasks:
        reasons.append(f"{late_tasks} overdue task{'s' if late_tasks != 1 else ''}")
    reasons.extend(mat_flags)
    reasons.extend(phase_flags)
    if hold:
        state = "waiting"
        v = hold_view(hold, today)
        if v["late"] or v["forgotten"]:
            state = "late"
    elif days >= STALE_DAYS:
        state = "stalled"
    elif late_tasks or mat_flags or phase_flags:
        state = "late"
    else:
        state = "ok"
    return {"state": state, "reasons": reasons}


def bulk(job_ids, today=None):
    """For the pipeline board: {job_id: {'hold': hold_view or None, 'tasks_total', 'tasks_done', 'late_tasks'}} in a few queries."""
    today = today or timezone.localdate()
    ids = list(job_ids)
    out = {i: {"hold": None, "tasks_total": 0, "tasks_done": 0, "late_tasks": 0} for i in ids}
    for h in JobHold.objects.filter(job_id__in=ids, cleared_at__isnull=True):
        out[h.job_id]["hold"] = hold_view(h, today)
    for r in Task.objects.filter(job_id__in=ids).values("job_id").annotate(
            total=Count("id"), done=Count("id", filter=Q(done_at__isnull=False)), late=Count("id", filter=Q(done_at__isnull=True, due_on__lt=today))):
        out[r["job_id"]].update(tasks_total=r["total"], tasks_done=r["done"], late_tasks=r["late"])
    return out


# ---- timeline -------------------------------------------------------------------------
def _day(dt):
    return timezone.localtime(dt).date() if hasattr(dt, "hour") else dt


def _state(day, today, done):
    if done:
        return "done"
    if day < today:
        return "late"
    return "today" if day == today else "ahead"


def timeline(job, today=None):
    """Everything dated on this job, oldest first: stage moves, visits, material orders, task due dates and holds."""
    today = today or timezone.localdate()
    ev = []

    def add(day, kind, text, state, sub=""):
        ev.append({"day": day, "kind": kind, "text": text, "state": state, "sub": sub})

    add(_day(job.created_at), "job", "Job created", "done")
    if job.sold_at:
        add(job.sold_at, "job", "Sold", "done")
    for h in JobStageHistory.objects.filter(job=job).select_related("from_stage", "to_stage").order_by("changed_at"):
        add(_day(h.changed_at), "stage", f"Moved to {h.to_stage.label}", "done", f"from {h.from_stage.label}" if h.from_stage_id else "")
    for v in ScheduleEntry.objects.filter(job=job).order_by("starts_at"):
        d = _day(v.starts_at)
        if v.status in DEAD_VISIT:
            add(d, "visit", f"{v.get_kind_display()} {v.get_status_display().lower()}", "dead")
        else:
            add(d, "visit", f"{v.get_kind_display()} visit", _state(d, today, v.status in DONE_VISIT), v.get_status_display() if v.status in DONE_VISIT else "")
    for o in MaterialOrder.objects.filter(job=job).select_related("supplier"):
        if o.placed_at:
            add(_day(o.placed_at), "material", f"Ordered from {o.supplier}", "done")
        if o.delivery_date:
            delivered = o.status == "delivered"
            if delivered and o.delivered_at:
                add(_day(o.delivered_at), "material", f"Delivered from {o.supplier}", "done", f"was due {o.delivery_date:%b} {o.delivery_date.day}" if _day(o.delivered_at) != o.delivery_date else "")
            else:
                add(o.delivery_date, "material", f"Delivery from {o.supplier}" + ("" if delivered else (" (expected)" if o.delivery_date >= today else " (not marked delivered)")),
                    _state(o.delivery_date, today, delivered), o.delivery_window)
        elif o.delivered_at:
            add(_day(o.delivered_at), "material", f"Delivered from {o.supplier}", "done")
    for t in Task.objects.filter(job=job).select_related("assigned_to"):
        if t.done_at:
            add(_day(t.done_at), "task", f"Done: {t.title}", "done", t.assigned_to.name if t.assigned_to_id else "")
        elif t.due_on:
            add(t.due_on, "task", f"Due: {t.title}", _state(t.due_on, today, False), t.assigned_to.name if t.assigned_to_id else "")
    for h in JobHold.objects.filter(job=job).order_by("started_at"):
        v = hold_view(h, today)
        add(_day(h.started_at), "hold", v["text"], "done")
        if h.cleared_at:
            add(_day(h.cleared_at), "hold", f"No longer waiting on {v['label'].lower()}", "done")
        elif h.expected_on:
            add(h.expected_on, "hold", f"Expected to clear: {v['label'].lower()}", _state(h.expected_on, today, False))
    order = {"job": 0, "stage": 1, "hold": 2, "material": 3, "visit": 4, "task": 5}
    ev.sort(key=lambda e: (e["day"], order.get(e["kind"], 9)))
    return ev


def timeline_preview(events, today=None, past_keep=2, future_keep=4):
    """A short slice of timeline() for the job page card: the most recent past items plus the upcoming ones, so a job with a long
    history doesn't bury what's coming up. Returns the full list unchanged when it's already short enough that there's nothing to hide."""
    today = today or timezone.localdate()
    if len(events) <= past_keep + future_keep:
        return events
    past = [e for e in events if e["day"] < today]
    future = [e for e in events if e["day"] >= today]
    return past[-past_keep:] + future[:future_keep]


def overview(job, today=None):
    """What the job page's status banner and progress show."""
    today = today or timezone.localdate()
    hold = active_hold(job)
    days = days_in_stage(job, today)
    steps = stage_steps(job)
    pos = next((i + 1 for i, st in enumerate(steps) if st["state"] == "now"), 0)
    count = len(steps) if steps else stage_position(job)[1]
    return {"hold": hold_view(hold, today) if hold else None, "days_in_stage": days, "stage_pos": pos, "stage_count": count, "steps": steps,
            "prev_stage": steps[pos - 2]["label"] if pos > 1 else "", "next_stage": steps[pos]["label"] if 0 < pos < len(steps) else "",
            "tasks": task_progress(job), "health": health(job, today, hold=hold, days=days),
            "past_holds": [hold_view(h, today) | {"started": _day(h.started_at), "cleared": _day(h.cleared_at)}
                           for h in JobHold.objects.filter(job=job, cleared_at__isnull=False).order_by("-cleared_at")[:5]]}


def handoff_summary(job, today=None):
    """
    The "Production handoff" card: once an estimate is accepted, what a PM needs to know without opening four
    other pages - which estimate, what's next, are materials ordered, who owns it. None for a job that has
    never had an estimate accepted (nothing to hand off yet), or that is already done (the same stages
    `health()` treats as closed - paid, warranty, lost, closed out): nothing left to hand off there either.
    """
    today = today or timezone.localdate()
    if job.stage.key in CLOSED_KEYS:
        return None
    est = job.estimates.filter(status=Estimate.Status.ACCEPTED).order_by("-accepted_at", "-version", "-pk").first()
    if not est:
        return None
    visit = next_work(job, today)
    work_day = timezone.localtime(visit.starts_at).date() if visit else None
    materials_state, materials_text = materials_readiness(job, work_day, today)
    return {
        "estimate": est, "visit": visit, "work_day": work_day, "owner": job.project_manager,
        "materials_state": materials_state, "materials_text": materials_text,
    }


def next_work(job, today=None):
    """The next tear-off or install visit that is not over, done or called off (the handoff's "next work"), or None."""
    today = today or timezone.localdate()
    start = timezone.make_aware(timezone.datetime.combine(today, timezone.datetime.min.time()))
    return (ScheduleEntry.objects.filter(job=job, kind__in=deliveries.WORK_KINDS, ends_at__gte=start)
            .exclude(status__in=deliveries.DEAD_VISIT).order_by("starts_at").first())


def materials_readiness(job, work_day, today=None, orders=None):
    """(state, text) for the handoff's Materials line. state: not_needed | issue | ordered | delivered | missing | none."""
    today = today or timezone.localdate()
    orders = deliveries.job_orders(job, today) if orders is None else orders
    open_orders = [r for r in orders if r["info"]["state"] != "delivered"]
    if job.no_materials:
        return "not_needed", "No materials needed for this job."
    if open_orders:
        bad_flags = [f for r in open_orders for f in r["info"]["flags"]]
        return ("issue" if any(r["info"]["bad"] for r in open_orders) else "ordered"), ("; ".join(bad_flags) if bad_flags else "Ordered.")
    if orders:
        return "delivered", "Delivered."
    if work_day and (work_day - today).days <= deliveries.NEED_ORDER_DAYS:
        return "missing", "Work is coming and nothing has been ordered yet."
    return "none", "Not ordered yet."


def waiting_jobs(today=None):
    """Open jobs that are on hold: [(job, hold_view)] with the longest waiting first."""
    today = today or timezone.localdate()
    rows = [(h.job, hold_view(h, today)) for h in JobHold.objects.filter(cleared_at__isnull=True).exclude(job__stage__key__in=CLOSED_KEYS).select_related("job__primary_contact", "job__site", "job__stage")]
    rows.sort(key=lambda r: -r[1]["days"])
    return rows


def attention_counts(today=None):
    """(holds past their expected date or forgotten, [names]) for the dashboard."""
    names = [j.primary_contact.name for j, v in waiting_jobs(today) if v["late"] or v["forgotten"]]
    return len(names), sorted(names)


def follow_ups_for(emp, today=None):
    """Open holds whose follow-up is assigned to this employee, soonest first, for My day."""
    today = today or timezone.localdate()
    rows = []
    qs = JobHold.objects.filter(follow_up_owner=emp, cleared_at__isnull=True).exclude(follow_up_task__done_at__isnull=False).select_related("job__primary_contact")
    for h in qs:
        v = hold_view(h, today)
        rows.append({"job_id": h.job_id, "job_number": h.job.job_number or "", "customer": h.job.primary_contact.name,
                     "reason": v["label"], "note": h.note, "follow_up_on": h.follow_up_on, "late": v["follow_up_late"]})
    rows.sort(key=lambda r: (r["follow_up_on"] is None, r["follow_up_on"] or today))
    return rows


def followup_owner_choices():
    """Active employees who could sensibly own a hold follow-up: ones whose login can already open a job page.
    An assignee who cannot see jobs would get a My day card linking to a page they can't open."""
    from .models import Employee
    return [e for e in Employee.objects.filter(active=True, user__isnull=False, user__is_active=True).select_related("user").order_by("name")
            if e.user.has_perm("core.view_job") or e.user.has_perm("core.change_job")]


def stuck_report(today=None):
    """Every open job that needs a look, grouped: {'waiting': [...], 'late': [...], 'stalled': [...], 'open': n}. Each row: job, health, hold, days, progress."""
    from django.db.models import OuterRef, Subquery

    today = today or timezone.localdate()
    latest = JobStageHistory.objects.filter(job=OuterRef("pk"), to_stage=OuterRef("stage")).order_by("-changed_at").values("changed_at")[:1]
    jobs = list(Job.objects.exclude(stage__key__in=CLOSED_KEYS).select_related("site", "primary_contact", "stage", "project_manager", "sales_rep").annotate(entered=Subquery(latest)))
    info = bulk([j.pk for j in jobs], today)
    mat = deliveries.flags_bulk([j.pk for j in jobs], today)
    ph = phases.flags_bulk([j.pk for j in jobs], today)
    out = {"waiting": [], "late": [], "stalled": [], "open": len(jobs)}
    for j in jobs:
        i = info[j.pk]
        days = max((today - timezone.localtime(j.entered or j.created_at).date()).days, 0)
        h = health(j, today, days=days, late_tasks=i["late_tasks"], mat_flags=mat.get(j.pk, []), phase_flags=ph.get(j.pk, []), hold=_Held(i["hold"]) if i["hold"] else False)
        if h["state"] in ("ok", "closed"):
            continue
        pct = round(100 * i["tasks_done"] / i["tasks_total"]) if i["tasks_total"] else None
        row = {"job": j, "health": h, "hold": i["hold"], "days": days, "pct": pct, "tasks_done": i["tasks_done"], "tasks_total": i["tasks_total"]}
        out["waiting" if h["state"] in ("waiting", "late") and i["hold"] else "late" if h["state"] == "late" else "stalled"].append(row)
    for k in ("waiting", "late", "stalled"):
        out[k].sort(key=lambda r: -(r["hold"]["days"] if r["hold"] else r["days"]))
    return out


def deposit_report(today=None):
    """Open jobs with a visit still ahead (not cancelled, rained out or done) and a DEPOSIT invoice that was sent but is not paid in full.
    Rows: job, invoice, balance (cents), next visit, days until it. Soonest visit first: the one about to happen without its deposit is the worry."""
    from django.db.models import Min
    from .models import Invoice

    today = today or timezone.localdate()
    start = timezone.make_aware(timezone.datetime.combine(today, timezone.datetime.min.time()))
    nxt = {r["job"]: r["first"] for r in ScheduleEntry.objects.filter(starts_at__gte=start).exclude(status__in=["cancelled", "rained_out", "done"])
           .values("job").annotate(first=Min("starts_at"))}
    if not nxt:
        return []
    invs = (Invoice.objects.filter(job_id__in=list(nxt), kind=Invoice.Kind.DEPOSIT, status=Invoice.Status.SENT)
            .exclude(job__stage__key__in=CLOSED_KEYS).select_related("job__primary_contact", "job__site", "job__stage").prefetch_related("lines", "payments"))
    rows, seen = [], set()
    for inv in invs:
        if inv.balance_cents <= 0:
            continue
        when = timezone.localtime(nxt[inv.job_id])
        rows.append({"job": inv.job, "invoice": inv, "balance": inv.balance_cents, "total": inv.total_cents, "visit": when, "days": (when.date() - today).days})
        seen.add(inv.job_id)
    rows.sort(key=lambda r: (r["visit"], r["job"].pk))
    return rows


class _Held:
    """Lets health() reuse a hold_view dict that bulk() already built (it only needs the same fields a JobHold has)."""
    def __init__(self, v):
        self.v = v
        self.reason, self.note, self.expected_on, self.pk = v["reason"], v["note"], v["expected_on"], v["id"]
        self.started_at = timezone.now() - timedelta(days=v["days"])
        self.follow_up_owner, self.follow_up_on, self.cleared_at = v.get("follow_up_owner"), v.get("follow_up_on"), None

    def get_reason_display(self):
        return dict(JobHold.Reason.choices).get(self.reason, self.reason)
