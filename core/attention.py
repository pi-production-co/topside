"""
"Needs attention": the short list of things on the dashboard that are quietly going wrong and
need a person. Every item is a count, a plain sentence and a link to where it gets fixed.

Only the groups the viewer may see are checked, and an item with nothing wrong is left out, so an
empty list means "all clear". Pure data layer (no HTML) so it can be unit-tested.
"""
from datetime import timedelta

from django.utils import timezone

from .dashboard import ACTIVE_VISIT
from . import claims as claim_logic
from . import corrections as corr
from .models import Estimate, ScheduleEntry, Task, TimeEntry

LOOKAHEAD_DAYS = 14          # same window as the dashboard's "nobody assigned" count
MISSED_DAYS = 14             # visits that ended in the last two weeks and were never closed out
ESTIMATE_WAIT_DAYS = 7
FORGOT_CLOCK_OUT_HOURS = 14
NAMES_SHOWN = 3


def _item(key, level, count, text, url, names=()):
    names = [n for n in names if n]
    more = max(len(names) - NAMES_SHOWN, 0)
    return {"key": key, "level": level, "count": count, "text": text, "url": url,
            "names": ", ".join(names[:NAMES_SHOWN]) + (f" and {more} more" if more else "")}


def _plural(n, one, many):
    return one if n == 1 else many


def double_booked(now, horizon):
    """[(who, customer A, customer B, day)] for crews, subs and people on two overlapping visits."""
    visits = {
        r["id"]: r for r in ScheduleEntry.objects.filter(status__in=ACTIVE_VISIT, ends_at__gt=now, starts_at__lt=horizon).values(
            "id", "starts_at", "ends_at", "job__primary_contact__name", "assigned_crew__name", "assigned_subcontractor__company")
    }
    lanes = {}
    for r in visits.values():
        if r["assigned_crew__name"]:
            lanes.setdefault(r["assigned_crew__name"], []).append(r)
        if r["assigned_subcontractor__company"]:
            lanes.setdefault(r["assigned_subcontractor__company"] + " (sub)", []).append(r)
    for link in ScheduleEntry.employees.through.objects.filter(scheduleentry_id__in=list(visits)).values("scheduleentry_id", "employee__name"):
        lanes.setdefault(link["employee__name"], []).append(visits[link["scheduleentry_id"]])
    out = []
    for who, lane in sorted(lanes.items()):
        lane = sorted(lane, key=lambda r: r["starts_at"])
        furthest = None
        for r in lane:
            if furthest and r["starts_at"] < furthest["ends_at"]:
                day = timezone.localtime(r["starts_at"])
                out.append((who, furthest["job__primary_contact__name"], r["job__primary_contact__name"], f"{day:%a} {day.month}/{day.day}", day.date()))
            if furthest is None or r["ends_at"] > furthest["ends_at"]:
                furthest = r
    return out


def build_attention(d, *, schedule=True, pipeline=True, money=True, time_clock=True, corrections=False, claims=False, tasks=False, materials=False, people=False, quickbooks=False, urls=None, now=None):
    """`d` is the Dashboard already built for this page (so nothing is counted twice)."""
    now = now or timezone.now()
    urls = urls or {}
    items = []

    if schedule:
        n = (d.schedule or {}).get("unassigned_count", 0)
        if n:
            items.append(_item("unassigned", "bad", n, f"{_plural(n, 'visit has', 'visits have')} nobody assigned in the next {LOOKAHEAD_DAYS // 7} weeks", urls.get("unassigned", "")))
        clashes = double_booked(now, now + timedelta(days=LOOKAHEAD_DAYS))
        if clashes:
            n = len(clashes)
            from . import schedule as sched
            first_day = min(d for *_, d in clashes)
            sched_url = urls.get("schedule", "")
            if sched_url:
                sched_url += f"{'&' if '?' in sched_url else '?'}start={sched.snap_to_monday(first_day).isoformat()}"
            items.append(_item("double_booked", "bad", n, f"{_plural(n, 'double-booking', 'double-bookings')} in the next {LOOKAHEAD_DAYS // 7} weeks",
                               sched_url, [f"{w}: {a} / {b}, {day}" for w, a, b, day, _ in clashes]))
        missed = ScheduleEntry.objects.filter(status__in=ACTIVE_VISIT, ends_at__lt=now, ends_at__gte=now - timedelta(days=MISSED_DAYS))
        n = missed.count()
        if n:
            items.append(_item("not_closed", "warn", n, f"{_plural(n, 'visit has', 'visits have')} come and gone without being marked done, rained out or cancelled", urls.get("past_visits", "")))

    if pipeline:
        stale = (d.pipeline or {}).get("stale_count", 0)
        if stale:
            days = d.pipeline["stale_days"]
            items.append(_item("stale", "warn", stale, f"{_plural(stale, 'job has', 'jobs have')} sat in the same stage for {days}+ days", urls.get("pipeline", "")))
        from . import job_status
        n, names = job_status.attention_counts(now.astimezone(timezone.get_current_timezone()).date() if timezone.is_aware(now) else None)
        if n:
            items.append(_item("holds_late", "warn", n, f"{_plural(n, 'job is', 'jobs are')} waiting past the date we expected, or with no date for {job_status.LONG_HOLD_DAYS}+ days", urls.get("stuck", ""), names))
        old = Estimate.objects.filter(status=Estimate.Status.SENT, sent_at__lt=now - timedelta(days=ESTIMATE_WAIT_DAYS))
        waiting = {(e["job_id"], e["version"]): e["job__primary_contact__name"] for e in old.values("job_id", "version", "job__primary_contact__name")}
        if waiting:
            n = len(waiting)
            items.append(_item("estimates", "warn", n, f"{_plural(n, 'estimate has', 'estimates have')} had no answer for {ESTIMATE_WAIT_DAYS}+ days", urls.get("estimates", ""), sorted(waiting.values())))

    if pipeline:
        from . import lead_alerts
        n, names = lead_alerts.waiting(now)
        if n:
            items.append(_item("leads_waiting", "bad", n, f"new {_plural(n, 'lead has', 'leads have')} not been called yet", urls.get("call_queue", "/app/call-queue/"), names))

    if pipeline:
        from . import lead_stall
        old = lead_stall.stalled(now)
        if old:
            n = len(old)
            items.append(_item("leads_stalled", "warn", n, f"{_plural(n, 'lead has', 'leads have')} gone quiet for {lead_stall.STALL_DAYS}+ days with no follow-up planned", urls.get("stalled_leads") or (__import__("django.urls", fromlist=["reverse"]).reverse("admin:core_prospect_changelist") + "?quiet=stalled"), [p.name for p in old[:8]]))

    if pipeline:
        from . import lead_inbox
        n = lead_inbox.unseen_count()
        if n:
            items.append(_item("lead_replies", "bad", n, f"{_plural(n, 'lead has', 'leads have')} emailed back and no one has read it", urls.get("call_queue", "/app/call-queue/")))

    if pipeline:
        from . import texting
        n = texting.unseen_count()
        if n:
            items.append(_item("text_replies", "bad", n, f"{_plural(n, 'person has', 'people have')} texted and no one has read it", urls.get("texts", "/app/texts/")))

    if money:
        r = d.receivables or {}
        if r.get("overdue_count"):
            n = r["overdue_count"]
            items.append(_item("overdue", "bad", n, f"{_plural(n, 'invoice is', 'invoices are')} past due", urls.get("invoices", "")))

    if time_clock:
        cutoff = now - timedelta(hours=FORGOT_CLOCK_OUT_HOURS)
        open_rows = list(TimeEntry.objects.filter(clock_out__isnull=True, clock_in__lt=cutoff).values_list("employee__name", flat=True))
        if open_rows:
            n = len(open_rows)
            items.append(_item("forgot_clock_out", "bad", n, f"{_plural(n, 'person has', 'people have')} been clocked in for {FORGOT_CLOCK_OUT_HOURS}+ hours (forgot to clock out?)", urls.get("open_clock", ""), sorted(open_rows)))
        waiting_hours = TimeEntry.objects.filter(clock_out__isnull=False, approved_at__isnull=True).count()
        if waiting_hours:
            items.append(_item("approve_hours", "warn", waiting_hours, f"{_plural(waiting_hours, 'time entry is', 'time entries are')} waiting for approval", urls.get("approve_hours", "")))

    if corrections:
        n = corr.pending_count()
        if n:
            items.append(_item("time_corrections", "warn", n, f"{_plural(n, 'request to fix hours is', 'requests to fix hours are')} waiting for you", urls.get("time_corrections", "")))

    if claims:
        due, quiet = claim_logic.attention_counts()
        if due:
            items.append(_item("claim_follow_ups", "bad", due, f"insurance {_plural(due, 'claim has a follow-up', 'claims have follow-ups')} due", urls.get("claims", "")))
        if quiet:
            items.append(_item("claims_quiet", "warn", quiet, f"insurance {_plural(quiet, 'claim has', 'claims have')} gone quiet ({claim_logic.QUIET_DAYS}+ days, nothing booked)", urls.get("claims", "")))

    if materials:
        from . import deliveries
        late_orders, no_order, names = deliveries.attention_counts()
        if late_orders:
            items.append(_item("orders_late", "bad", late_orders, f"material {_plural(late_orders, 'order is', 'orders are')} late, or will arrive after the crew", urls.get("deliveries", ""), names))
        if no_order:
            items.append(_item("need_order", "bad", no_order, f"{_plural(no_order, 'job has', 'jobs have')} work scheduled in the next {deliveries.NEED_ORDER_DAYS} days with no materials ordered", urls.get("materials_worklist") or urls.get("deliveries", "")))

    if pipeline:
        from . import phases as phases_mod
        n, names = phases_mod.attention_counts()
        if n:
            items.append(_item("phases_late", "bad", n, f"{_plural(n, 'job has', 'jobs have')} a project phase behind schedule", urls.get("gantt", ""), names))

    if people:
        from . import job_people
        n, names = job_people.attention_counts()
        if n:
            items.append(_item("jobs_missing_people", "warn", n, f"{_plural(n, 'job is', 'jobs are')} missing an estimator, a project manager or a crew", urls.get("job_people", ""), names))

    if tasks:
        late = list(Task.objects.filter(done_at__isnull=True, due_on__lt=timezone.localdate()).values_list("assigned_to__name", flat=True))
        if late:
            n = len(late)
            who = sorted({w or "Nobody yet" for w in late})
            items.append(_item("tasks_overdue", "bad", n, f"{_plural(n, 'task is', 'tasks are')} overdue", urls.get("tasks", ""), who))

    if quickbooks:                                   # r371: nothing meant for QuickBooks may sit unseen (core/qbd_start.py)
        from . import qbd_start
        n, url, parts = qbd_start.alert(now=now)
        if n:
            items.append(_item("qbd_waiting", "warn", n, f"{_plural(n, 'thing has', 'things have')} waited more than {qbd_start.ALERT_DAYS} days to go to QuickBooks", url, parts))

    items.sort(key=lambda i: 0 if i["level"] == "bad" else 1)
    return items
