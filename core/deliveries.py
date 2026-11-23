"""
Materials tracking (r170): where every order stands, whether it will arrive before the crew does, and what has gone quiet.

Builds on the purchase orders in core/material_lists.py. An order is open until it is marked delivered. The "work day" of a job is its
next scheduled tear-off or install; an order due after that day, or not delivered when that day is near, is flagged.
No HTML in here, so it can be unit-tested.
"""
from datetime import datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from .models import Job, MaterialList, MaterialOrder, ScheduleEntry

WORK_KINDS = ("tearoff", "install")
DEAD_VISIT = ("done", "cancelled", "rained_out")
CLOSED_STAGES = ("lost", "paid", "warranty", "closed_out")
SOON_DAYS = 7                  # "due this week"
NEED_ORDER_DAYS = 14           # work scheduled within this many days with nothing ordered
CRUNCH_DAYS = 3                # work this close and the materials are not here yet
NO_DATE_DAYS = 2               # placed this long ago and still no delivery date


class DeliveryError(Exception):
    """A change that is not allowed. The message is shown as-is."""


def may_see(user):
    return user.has_perm("core.view_materialorder") or user.has_perm("core.change_materialorder")


def may_change(user):
    return user.has_perm("core.change_materialorder")


# ---- changing an order ------------------------------------------------------------------
def mark_delivered(order, user=None, when=None):
    when = when or timezone.now()
    if order.status == "draft":
        raise DeliveryError("This order is still a draft. Mark it placed first.")
    order.status = "delivered"
    order.delivered_at = when
    order.delivered_by = user if getattr(user, "pk", None) else None
    order.save(update_fields=["status", "delivered_at", "delivered_by", "updated_at"])
    return order


def undo_delivered(order):
    if order.status != "delivered":
        raise DeliveryError("This order is not marked delivered.")
    order.status = "confirmed" if order.confirmed_at else "placed"
    order.delivered_at = None
    order.delivered_by = None
    order.save(update_fields=["status", "delivered_at", "delivered_by", "updated_at"])
    return order


def reschedule(order, day, window="", confirmation=None):
    """Set the delivery date and window (and the supplier's confirmation number when given). An empty day clears the date."""
    if order.status == "delivered":
        raise DeliveryError("This order was already delivered.")
    order.delivery_date = day
    order.delivery_window = " ".join((window or "").split())[:50]
    fields = ["delivery_date", "delivery_window", "updated_at"]
    if confirmation is not None:
        order.confirmation_no = " ".join(confirmation.split())[:40]
        fields.append("confirmation_no")
    order.save(update_fields=fields)
    return order


# ---- reading ------------------------------------------------------------------------------
def work_days(job_ids, today=None):
    """{job_id: date of the next scheduled tear-off or install}."""
    today = today or timezone.localdate()
    start = timezone.make_aware(datetime.combine(today, time.min))
    out = {}
    q = ScheduleEntry.objects.filter(job_id__in=list(job_ids), kind__in=WORK_KINDS, ends_at__gte=start).exclude(status__in=DEAD_VISIT).order_by("starts_at")
    for v in q.values("job_id", "starts_at"):
        out.setdefault(v["job_id"], timezone.localtime(v["starts_at"]).date())
    return out


def work_started(job_ids, today=None):
    """Job ids whose tear-off or install has already begun (so materials have evidently arrived and a missing date is no longer news)."""
    now = timezone.now()
    return set(ScheduleEntry.objects.filter(job_id__in=list(job_ids), kind__in=WORK_KINDS, starts_at__lt=now).exclude(status__in=("cancelled", "rained_out")).values_list("job_id", flat=True))


def classify(order, work_day=None, today=None, started=False):
    """{'state', 'flags': [plain sentences], 'bad': bool, 'slip': days the date has moved later (0 if none)}."""
    today = today or timezone.localdate()
    d = order.delivery_date
    flags, bad = [], False
    slip = max((d - order.promised_date).days, 0) if d and order.promised_date else 0
    if order.status == "delivered":
        return {"state": "delivered", "flags": [], "bad": False, "slip": slip}
    if order.status == "draft":
        state = "draft"
        if work_day and (work_day - today).days <= NEED_ORDER_DAYS:
            flags.append(f"Work starts {work_day:%b} {work_day.day} and this order has not been placed")
            bad = True
    else:
        state = order.status
        if d is None and order.status == "partial":
            flags.append("Partly delivered and the supplier has not given a date for the rest")
            bad = True
        elif d is None:
            if not started and order.placed_at and (today - timezone.localtime(order.placed_at).date()).days >= NO_DATE_DAYS:
                flags.append("Placed but the supplier has not given a delivery date")
                bad = True
        elif d < today:
            flags.append(f"Due {d:%b} {d.day}, {(today - d).days} day{'s' if (today - d).days != 1 else ''} ago, not marked delivered")
            state, bad = "late", True
        if d and work_day and d > work_day:
            flags.append(f"Arrives {d:%b} {d.day}, after the crew starts on {work_day:%b} {work_day.day}")
            bad = True
        elif work_day and (work_day - today).days <= CRUNCH_DAYS and not (d and d <= work_day and d >= today):
            flags.append(f"Crew starts {work_day:%b} {work_day.day} and the materials are not here yet")
            bad = True
    if slip:
        flags.append(f"Date moved {slip} day{'s' if slip != 1 else ''} later than first promised")
    return {"state": state, "flags": flags, "bad": bad, "slip": slip}


def open_orders():
    """Orders still to arrive. Orders imported from QuickBooks (they carry its number) with no delivery date are history, not something to chase."""
    return (MaterialOrder.objects.exclude(status="delivered").exclude(job__stage__key__in=CLOSED_STAGES).exclude(~Q(source_ref="") & Q(delivery_date__isnull=True))
            .select_related("job__primary_contact", "job__site", "supplier").order_by("delivery_date", "pk"))


def board(today=None):
    """
    {'groups': [(key, title, [rows])], 'need_order': [rows], 'open': n}. A row: order, job, info (classify), work_day.
    Each order is in the first group that fits: late, crunch (arrives after / not here for the crew), not placed, no date, due soon, later.
    """
    today = today or timezone.localdate()
    orders = list(open_orders())
    wd = work_days({o.job_id for o in orders}, today)
    started = work_started({o.job_id for o in orders}, today)
    groups = {k: [] for k in ("late", "crunch", "draft", "nodate", "soon", "later")}
    for o in orders:
        info = classify(o, wd.get(o.job_id), today, o.job_id in started)
        row = {"order": o, "job": o.job, "info": info, "work_day": wd.get(o.job_id)}
        if info["state"] == "late":
            groups["late"].append(row)
        elif info["bad"] and o.status != "draft" and o.delivery_date:
            groups["crunch"].append(row)
        elif o.status == "draft":
            groups["draft"].append(row)
        elif o.delivery_date is None:
            groups["nodate"].append(row)
        elif (o.delivery_date - today).days <= SOON_DAYS:
            groups["soon"].append(row)
        else:
            groups["later"].append(row)
    titles = [("late", "Late: past the delivery date and not marked delivered"), ("crunch", "Crew will be there before the materials"),
              ("nodate", "Placed or partly delivered, no delivery date yet"), ("draft", "Not placed yet"),
              ("soon", f"Arriving in the next {SOON_DAYS} days"), ("later", "Arriving later")]
    return {"groups": [(k, t, groups[k]) for k, t in titles], "need_order": jobs_needing_orders(today), "open": len(orders)}


def jobs_needing_orders(today=None):
    """Jobs with a tear-off or install coming up within NEED_ORDER_DAYS and no order that has been placed."""
    today = today or timezone.localdate()
    horizon = today + timedelta(days=NEED_ORDER_DAYS)
    jobs = Job.objects.exclude(stage__key__in=CLOSED_STAGES).exclude(job_type=Job.JobType.PMP).filter(needs_materials=True).filter(
        schedule_entries__kind__in=WORK_KINDS, schedule_entries__starts_at__date__lte=horizon, schedule_entries__ends_at__gte=timezone.now()
    )
    ids = list(jobs.values_list("pk", flat=True).distinct())
    placed = set(MaterialOrder.objects.filter(job_id__in=ids).exclude(status="draft").values_list("job_id", flat=True))
    wd = work_days([i for i in ids if i not in placed], today)
    drafts = set(MaterialOrder.objects.filter(job_id__in=list(wd), status="draft").values_list("job_id", flat=True))
    lists = set(MaterialList.objects.filter(job_id__in=list(wd)).values_list("job_id", flat=True))
    rows = []
    for j in Job.objects.filter(pk__in=wd).select_related("primary_contact", "site", "stage", "project_manager"):
        if wd[j.pk] <= horizon:
            rows.append({"job": j, "work_day": wd[j.pk], "has_draft": j.pk in drafts, "has_list": j.pk in lists, "owner": j.project_manager})
    rows.sort(key=lambda r: r["work_day"])
    return rows


def job_orders(job, today=None):
    """This job's orders, newest first, each with its classification (for the job page)."""
    today = today or timezone.localdate()
    wd = work_days([job.pk], today).get(job.pk)
    started = job.pk in work_started([job.pk], today)
    return [{"order": o, "info": classify(o, wd, today, started), "work_day": wd} for o in job.material_orders.select_related("supplier").order_by("-pk")]


def job_flags(job, today=None):
    """Plain sentences about this job's materials that need a look (used by the job's health)."""
    return flags_bulk([job.pk], today).get(job.pk, [])


def flags_bulk(job_ids, today=None):
    """{job_id: [sentences]} for the jobs with open orders that are late, short on time or missing a date, plus work coming with nothing ordered."""
    today = today or timezone.localdate()
    ids = list(job_ids)
    out = {}
    orders = list(MaterialOrder.objects.filter(job_id__in=ids).exclude(status="delivered").exclude(~Q(source_ref="") & Q(delivery_date__isnull=True)).select_related("supplier"))
    wd = work_days(ids, today)
    started = work_started(ids, today)
    for o in orders:
        info = classify(o, wd.get(o.job_id), today, o.job_id in started)
        for f in info["flags"]:
            if "moved" in f:
                continue
            out.setdefault(o.job_id, []).append(f"{o.supplier}: {f[0].lower()}{f[1:]}")
    have = set(MaterialOrder.objects.filter(job_id__in=ids).exclude(status="draft").values_list("job_id", flat=True))
    have |= set(Job.objects.filter(pk__in=ids).filter(Q(job_type=Job.JobType.PMP) | Q(needs_materials=False)).values_list("pk", flat=True))   # PMP and no-materials jobs never need an order
    for jid, day in wd.items():
        if jid not in have and (day - today).days <= NEED_ORDER_DAYS:
            out.setdefault(jid, []).append(f"Work starts {day:%b} {day.day} and no materials are ordered")
    return out


def attention_counts(today=None):
    """(orders late or short on time, jobs with work coming and nothing ordered, names)."""
    b = board(today)
    late = [r for k, _, rows in b["groups"] if k in ("late", "crunch") for r in rows]
    names = sorted({r["job"].primary_contact.name for r in late} | {r["job"].primary_contact.name for r in b["need_order"]})
    return len(late), len(b["need_order"]), names
