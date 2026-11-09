"""
Close out old imported jobs.

Housecall Pro left hundreds of jobs sitting in open stages that nobody will touch again, and they crowd the
pipeline, the dashboard counts and the schedule's "needs attention" lists. This finds them and moves them to a
"Closed out" stage in one step.

The rule (kept deliberately cautious): a job qualifies only if ALL of these are true
  - it came from the Housecall Pro import,
  - it is not already in a finished stage (paid, warranty, lost, closed out),
  - nothing has happened on it for 90 days (no visit, text, call, note or payment, and the date in its name is old),
  - it has no visit still coming up,
  - nothing is owed on its sent invoices.

Closing out is a normal stage move recorded in the job's stage history, so it is reversible: move the job to any
other stage from its page (or the pipeline) and it is open again. Nothing is deleted.
"""
import re
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .models import Communication, Invoice, Job, JobStageHistory, Note, Payment, ScheduleEntry, StageDefinition

STAGE_KEY = "closed_out"
STAGE_LABEL = "Closed out"
QUIET_DAYS = 90
FINISHED = {"paid", "warranty", "lost", STAGE_KEY}
UPCOMING = ("planned", "confirmed", "in_progress")
_NAME_DATE = re.compile(r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})")


def _aware(d):
    if d is None:
        return None
    if isinstance(d, datetime):
        return d if timezone.is_aware(d) else timezone.make_aware(d)
    return timezone.make_aware(datetime.combine(d, time(12, 0)))


def name_date(job):
    """The real date Housecall Pro put in the job's name ('Repair 2026.11.02'), or None."""
    m = _NAME_DATE.search(job.name or "")
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _latest(model, field, job_ids, job_field="job_id"):
    return {r[job_field]: r["m"] for r in model.objects.filter(**{f"{job_field}__in": job_ids}).values(job_field).annotate(m=Max(field))}


def find(now=None, quiet_days=QUIET_DAYS):
    """
    Returns dict(rows=[{job, last, days, why}], kept_owed=int, kept_upcoming=int, kept_recent=int).
    `rows` is everything that qualifies, oldest first.
    """
    now = now or timezone.now()
    cutoff = now - timedelta(days=quiet_days)
    candidates = list(Job.objects.exclude(hcp_id="").exclude(stage__key__in=FINISHED)
                      .select_related("stage", "primary_contact", "site").order_by("pk"))
    ids = [j.pk for j in candidates]
    if not ids:
        return {"rows": [], "kept_owed": 0, "kept_upcoming": 0, "kept_recent": 0, "total": 0}

    visits_end = _latest(ScheduleEntry, "ends_at", ids)
    comms = _latest(Communication, "sent_at", ids)
    notes = _latest(Note, "created_at", ids)
    pays = {}
    for r in Payment.objects.filter(invoice__job_id__in=ids).values("invoice__job_id").annotate(m=Max("received_at")):
        pays[r["invoice__job_id"]] = r["m"]
    upcoming = set(ScheduleEntry.objects.filter(job_id__in=ids, status__in=UPCOMING, ends_at__gte=now).values_list("job_id", flat=True))

    owed = set()
    for inv in Invoice.objects.filter(job_id__in=ids, status=Invoice.Status.SENT).prefetch_related("lines", "payments"):
        if inv.total_cents - sum(p.amount_cents for p in inv.payments.all()) > 0:
            owed.add(inv.job_id)

    rows, kept_owed, kept_upcoming, kept_recent = [], 0, 0, 0
    for j in candidates:
        if j.pk in upcoming:
            kept_upcoming += 1
            continue
        signals = [_aware(visits_end.get(j.pk)), _aware(comms.get(j.pk)), _aware(notes.get(j.pk)), _aware(pays.get(j.pk)), _aware(name_date(j))]
        signals = [s for s in signals if s]
        last = max(signals) if signals else j.created_at       # no sign of life at all: count from when it was imported
        if last > cutoff:
            kept_recent += 1
            continue
        if j.pk in owed:
            kept_owed += 1
            continue
        rows.append({"job": j, "last": last, "days": (now - last).days})
    rows.sort(key=lambda r: r["last"])
    return {"rows": rows, "kept_owed": kept_owed, "kept_upcoming": kept_upcoming, "kept_recent": kept_recent, "total": len(candidates)}


def closed_stage():
    """The 'Closed out' stage, made on first use so no setup step is needed."""
    last = StageDefinition.objects.order_by("-sort_order").first()
    stage, _ = StageDefinition.objects.get_or_create(
        key=STAGE_KEY, defaults={"label": STAGE_LABEL, "sort_order": (last.sort_order + 10) if last else 10, "applies_to": "both"})
    return stage


def close_out(job_ids, user=None, now=None):
    """Move the ticked jobs (only ones that still qualify right now) to Closed out. Returns how many moved."""
    wanted = {int(i) for i in job_ids}
    ok = [r["job"] for r in find(now)["rows"] if r["job"].pk in wanted]
    if not ok:
        return 0
    stage = closed_stage()
    with transaction.atomic():
        for j in ok:
            old = j.stage
            j.stage = stage
            j.save(update_fields=["stage", "updated_at"])
            JobStageHistory.objects.create(job=j, from_stage=old, to_stage=stage, changed_by=user)
    return len(ok)
