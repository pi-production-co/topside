"""
The top of the job overview page (r374): the production summary strip and the "Needs attention" list.

Nothing new is decided here. Every line comes from rules Topside already has, so the page agrees with the rest of the app:
  * the owner is the job's project manager (the handoff's "Owner"), the follow-up owner is the active hold's (core/job_status.py);
  * the next visit is the handoff's next work (the next tear-off or install not over or called off), else the next visit of any kind;
  * material readiness is the handoff's Materials line (job_status.materials_readiness);
  * the attention items are the same things job_status.health() turns into sentences (the hold, too long in a stage, overdue tasks,
    material flags from core/deliveries.py, phase flags from core/phases.py) plus the handoff's two gaps (no work scheduled, no PM),
    each said once, with the action the page already offers for it.
Who may see what is unchanged: material items and readiness only for a login that may see materials (as the handoff's Materials line),
and each action only when the page would show that link or button anyway. No HTML in here.
"""
from django.urls import reverse
from django.utils import timezone

from . import deliveries, job_status, material_lists, phases


def _day(d):
    return f"{d:%b} {d.day}"


def _days(n):
    return f"{n} day{'s' if n != 1 else ''}"


def may_see_materials(user, job):
    return deliveries.may_see(user) or material_lists.can_view(user, job)


def summary(job, user, *, status, handoff, upcoming, edit_url, today=None):
    """{'owner', 'follow_up', 'visit', 'materials', 'handoff'} for the strip under the title."""
    today = today or timezone.localdate()
    work = handoff["visit"] if handoff else job_status.next_work(job, today)
    visit = work or (upcoming[0]["visit"] if upcoming else None)
    hold = status.get("hold")
    follow_up = None
    if hold:
        follow_up = {"owner": hold["follow_up_owner"], "on": hold["follow_up_on"], "late": hold["follow_up_late"]}
    materials = None
    if may_see_materials(user, job) and status["health"]["state"] != "closed":       # a closed job has nothing left to get ready
        if handoff and handoff.get("materials_state"):
            state, text = handoff["materials_state"], handoff["materials_text"]
        else:
            state, text = job_status.materials_readiness(job, timezone.localtime(work.starts_at).date() if work else None, today)
        materials = {"state": state, "text": text, "ready": state in ("delivered", "not_needed", "ordered"), "bad": state in ("issue", "missing")}
    return {
        "owner": job.project_manager,
        "assign_url": edit_url if user.has_perm("core.change_job") and not job.project_manager_id else "",
        "follow_up": follow_up,
        "visit": visit, "visit_is_work": bool(work and visit and work.pk == visit.pk),
        "materials": materials,
        "handoff": handoff,
    }


def attention(job, user, *, status, handoff, orders, urls, tasks_on, today=None):
    """
    [{'key', 'tone': 'bad' | 'warn', 'label', 'meta', 'context': [text], 'links': [{'text', 'url'}], 'action': {'text', 'url'} or None}], most pressing first.
    urls: the page's own links ('edit', 'add_visit', 'materials', 'timeline'); an empty one means this login does not get that action.
    """
    today = today or timezone.localdate()
    if status["health"]["state"] == "closed":
        return []
    items = []
    hold = status.get("hold")
    can_hold = job_status.may_change(user)

    if hold:
        ctx = []
        if hold["note"]:
            ctx.append(hold["note"])
        if hold["expected_on"]:
            ctx.append(f"Expected {_day(hold['expected_on'])}" + (", now past" if hold["late"] else ""))
        elif hold["forgotten"]:
            ctx.append("No expected date set")
        if hold["follow_up_owner"]:
            fu = f"Follow-up: {hold['follow_up_owner'].name}"
            if hold["follow_up_on"]:
                fu += f", overdue (was due {_day(hold['follow_up_on'])})" if hold["follow_up_late"] else f", by {_day(hold['follow_up_on'])}"
            ctx.append(fu)
        else:
            ctx.append("No follow-up owner")
        items.append({"key": "hold", "tone": "bad" if (hold["late"] or hold["forgotten"] or hold["follow_up_late"]) else "warn",
                      "label": f"Waiting on {hold['label'].lower()}", "meta": _days(hold["days"]), "context": ctx, "links": [],
                      "action": {"text": "Update waiting status", "url": "#jo-hold"} if can_hold else None})

    if may_see_materials(user, job):
        items += _material_items(job, user, orders, urls, today)

    if handoff and not handoff["work_day"]:
        items.append({"key": "unscheduled", "tone": "warn", "label": "No work scheduled", "meta": "",
                      "context": ["Sold, and no tear-off or install is on the calendar."], "links": [],
                      "action": {"text": "Add a visit", "url": urls["add_visit"]} if urls.get("add_visit") else None})
    if handoff and not job.project_manager_id:
        items.append({"key": "unassigned", "tone": "warn", "label": "No project manager", "meta": "",
                      "context": ["Nobody owns production on this job yet."], "links": [],
                      "action": {"text": "Assign a PM", "url": urls["edit"]} if user.has_perm("core.change_job") else None})

    late_tasks = job.tasks.filter(done_at__isnull=True, due_on__lt=today).count()
    if late_tasks:
        items.append({"key": "tasks", "tone": "bad", "label": f"{late_tasks} overdue task{'s' if late_tasks != 1 else ''}", "meta": "",
                      "context": [], "links": [], "action": {"text": "Open tasks", "url": "#jo-tasks"} if tasks_on else None})

    flags = phases.job_flags(job, today)
    if flags:
        items.append({"key": "phases", "tone": "bad", "label": "Project timeline behind", "meta": f"{len(flags)} phase{'s' if len(flags) != 1 else ''}",
                      "context": flags, "links": [], "action": {"text": "Open the Gantt chart", "url": urls["timeline"]}})

    days = status["days_in_stage"]
    if not hold and days >= job_status.STALE_DAYS:
        items.append({"key": "stalled", "tone": "warn", "label": f"No movement in {job.stage.label}", "meta": _days(days),
                      "context": [f"No stage change for {_days(days)}."], "links": [],
                      "action": {"text": "Change the stage", "url": urls["edit"]} if user.has_perm("core.change_job") else None})
    return items


def _material_items(job, user, orders, urls, today):
    """Past-due deliveries summarised as one item (each still listed), other order problems as another, and work coming with nothing ordered."""
    order_link = deliveries.may_see(user)
    mat_action = {"text": "Open materials", "url": urls["materials"]} if material_lists.can_view(user, job) else {"text": "See the orders", "url": "#jo-materials"}
    live = [r for r in orders if r["info"]["state"] != "delivered" and not (r["order"].source_ref and r["order"].delivery_date is None)]   # same orders job_flags looks at
    out = []
    late = [r for r in live if r["info"]["state"] == "late"]
    if late:
        worst = max((today - r["order"].delivery_date).days for r in late)
        rows = [{"text": f"{r['order'].supplier.name}" + (f" PO {r['order'].po_number}" if r["order"].po_number else "") + f": due {_day(r['order'].delivery_date)}",
                 "url": reverse("order_page", args=[r["order"].pk]) if order_link else ""} for r in late]
        out.append({"key": "late_delivery", "tone": "bad", "label": "Delivery overdue" if len(late) == 1 else f"{len(late)} deliveries overdue",
                    "meta": f"{_days(worst)} late" if len(late) == 1 else f"up to {_days(worst)} late", "context": [], "links": rows, "action": mat_action})
    other = []
    for r in live:
        for f in r["info"]["flags"]:
            if "moved" in f or (r["info"]["state"] == "late" and f.startswith("Due ")):
                continue
            other.append(f"{r['order'].supplier.name}: {f[0].lower()}{f[1:]}")
    if other:
        out.append({"key": "materials", "tone": "bad", "label": "Materials not ready", "meta": "", "context": other, "links": [], "action": mat_action})
    if not job.no_materials and not orders:                      # a draft order says "not placed" itself, above
        wd = deliveries.work_days([job.pk], today).get(job.pk)
        if wd and (wd - today).days <= deliveries.NEED_ORDER_DAYS:
            out.append({"key": "unordered", "tone": "bad", "label": "Nothing ordered", "meta": f"work starts {_day(wd)}",
                        "context": [f"Work starts {_day(wd)} and no materials are ordered."], "links": [], "action": mat_action})
    return out
