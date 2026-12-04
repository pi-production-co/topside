"""
Data layer and move rules for the sales pipeline (Kanban) board.

Columns are StageDefinition rows, so adding or reordering a stage in the admin
changes the board with no code change. Free of HTML so it can be unit-tested.
"""
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone

from .models import Employee, Job, JobStageHistory, ScheduleEntry, StageDefinition

CLOSED_KEYS = {"paid", "warranty", "lost", "closed_out"}
STALE_DAYS = 14
SORTS = {"stale": "Oldest in stage", "value": "Highest value", "newest": "Newest"}


class PipelineError(Exception):
    """A move that is not allowed. The message is shown as-is."""


def whole_dollars(cents):
    """12345600 -> '123,456' (the board shows whole dollars; exact cents live on the job)."""
    return f"{int((cents + 50) // 100 if cents >= 0 else -((-cents + 50) // 100)):,}"


@dataclass
class Card:
    job: Job
    days_in_stage: int
    stale: bool
    hold: dict = None               # the open "waiting on" record as plain values (core/job_status.py), if any
    tasks_total: int = 0
    tasks_done: int = 0
    late_tasks: int = 0

    @property
    def pct(self):
        return round(100 * self.tasks_done / self.tasks_total) if self.tasks_total else None

    @property
    def value_cents(self):
        return self.job.contract_total_cents

    @property
    def value_display(self):
        return whole_dollars(self.value_cents)


@dataclass
class Column:
    stage: StageDefinition
    cards: list = field(default_factory=list)
    closed: bool = False
    insurance_only: bool = False

    @property
    def total_cents(self):
        return sum(c.value_cents for c in self.cards)

    @property
    def total_cents_display(self):
        return whole_dollars(self.total_cents)

    @property
    def stale_count(self):
        return sum(1 for c in self.cards if c.stale)


@dataclass
class Pipeline:
    columns: list
    job_count: int
    open_value_cents: int
    stale_count: int
    held_count: int = 0

    @property
    def open_value_display(self):
        return whole_dollars(self.open_value_cents)


def stage_applies(stage, job):
    return stage.applies_to in ("both", job.track)


def build_pipeline(*, job_type="", rep=None, q="", sort="stale", show_closed=False, today=None):
    today = today or timezone.localdate()
    sort = sort if sort in SORTS else "stale"

    stages = StageDefinition.objects.all()
    if not show_closed:
        stages = stages.exclude(key__in=CLOSED_KEYS)
    if job_type == "insurance":
        stages = stages.filter(applies_to__in=["both", "insurance"])
    elif job_type in ("retail", "repair", "construction", "commercial"):
        stages = stages.filter(applies_to__in=["both", "retail"])
    stages = list(stages)

    latest_move = (
        JobStageHistory.objects.filter(job=OuterRef("pk"), to_stage=OuterRef("stage"))
        .order_by("-changed_at")
        .values("changed_at")[:1]
    )
    jobs = (
        Job.objects.filter(stage__in=stages)
        .select_related("site", "primary_contact", "sales_rep", "stage")
        .annotate(entered_stage_at=Subquery(latest_move))
    )
    if job_type in dict(Job.JobType.choices):
        jobs = jobs.filter(job_type=job_type)
    if rep == "none":
        jobs = jobs.filter(sales_rep__isnull=True)
    elif rep:
        jobs = jobs.filter(sales_rep_id=rep)
    q = (q or "").strip()
    if q:
        jobs = jobs.filter(
            Q(primary_contact__name__icontains=q)
            | Q(site__address__icontains=q)
            | Q(job_number__icontains=q)
            | Q(site__city__icontains=q)
        )

    jobs = list(jobs)
    from . import job_status
    extra = job_status.bulk([j.pk for j in jobs], today)
    columns = {s.pk: Column(stage=s, closed=s.key in CLOSED_KEYS, insurance_only=s.applies_to == "insurance") for s in stages}
    for job in jobs:
        since = job.entered_stage_at or job.created_at
        days = max((today - timezone.localtime(since).date()).days, 0)
        x = extra[job.pk]
        columns[job.stage_id].cards.append(Card(job=job, days_in_stage=days, stale=days >= STALE_DAYS and not columns[job.stage_id].closed and not x["hold"],
                                                hold=x["hold"], tasks_total=x["tasks_total"], tasks_done=x["tasks_done"], late_tasks=x["late_tasks"]))

    for col in columns.values():
        if sort == "value":
            col.cards.sort(key=lambda c: (-c.value_cents, -c.days_in_stage))
        elif sort == "newest":
            col.cards.sort(key=lambda c: c.job.created_at, reverse=True)
        else:
            col.cards.sort(key=lambda c: (-c.days_in_stage, c.job.pk))

    cols = [columns[s.pk] for s in stages]
    open_cols = [c for c in cols if not c.closed]
    return Pipeline(
        columns=cols,
        job_count=sum(len(c.cards) for c in cols),
        open_value_cents=sum(c.total_cents for c in open_cols),
        stale_count=sum(c.stale_count for c in cols),
        held_count=sum(1 for c in open_cols for card in c.cards if card.hold),
    )


def reps():
    return Employee.objects.filter(sold_jobs__isnull=False).distinct().order_by("name")


# ---------------------------------------------------------------------------
# Moving a card
# ---------------------------------------------------------------------------
def move_job(job, stage_id, user=None, from_stage_id=None):
    """
    Move `job` into stage `stage_id`. Returns dict(job, summary, warnings, undo).
    Raises PipelineError (nothing changed) if the stage doesn't exist, is the
    current stage, or doesn't apply to this kind of job, or (r367) if the job is no
    longer in the stage it was seen in: `from_stage_id` when the board sends it,
    else the stage `job` was loaded with.
    """
    expected_stage_id = from_stage_id if from_stage_id is not None else job.stage_id
    stage = StageDefinition.objects.filter(pk=stage_id).first()
    if not stage:
        raise PipelineError("That stage no longer exists. Refresh the page.")
    if stage.pk == job.stage_id:
        raise PipelineError("It is already in that stage.")
    if not stage_applies(stage, job):
        raise PipelineError(f"'{stage.label}' only applies to {stage.get_applies_to_display().lower()} jobs, and {job.job_number} is {job.get_job_type_display().lower()}.")

    from . import checklists            # imported here: checklists -> photos -> myday -> pipeline
    held = checklists.blocker_message(job, stage)
    if held:
        raise PipelineError(held)

    today = timezone.localdate()
    notes = []
    with transaction.atomic():
        # r367: two people moving the same card at once both passed the checks above and both saved, leaving two history rows (and one
        # move silently replacing the other). Holding the job's row and re-reading it means the second one sees the first one's move and stops.
        # Re-reading also means the save below writes the job as it is now, not as it was when this request loaded it.
        Job.objects.select_for_update().filter(pk=job.pk).first()
        job.refresh_from_db()
        if job.stage_id != expected_stage_id:
            raise PipelineError(f"{job.job_number} was just moved to {job.stage.label} by someone else. Refresh the page to see where it is now.")
        if stage.pk == job.stage_id:
            raise PipelineError("It is already in that stage.")
        old_stage = job.stage
        undo = {"job": job.pk, "to_stage": stage.pk, "from_stage": old_stage.pk,
                "sold_at": job.sold_at.isoformat() if job.sold_at else None,
                "completed_at": job.completed_at.isoformat() if job.completed_at else None}
        job.stage = stage
        if stage.key == "contracted" and not job.sold_at:
            job.sold_at = today
            notes.append("sold date set to today")
        if stage.key == "complete" and not job.completed_at:
            job.completed_at = today
            notes.append("completed date set to today")
        job.save()
        hist = JobStageHistory.objects.create(job=job, from_stage=old_stage, to_stage=stage, changed_by=user)
    undo["history_id"] = hist.pk

    warnings = []
    if stage.key == "contracted" and not job.contract_total_cents:
        warnings.append("This job has no contract total yet. Enter it on the job.")
    if stage.key in ("scheduled", "in_progress") and not job.schedule_entries.exclude(status=ScheduleEntry.Status.CANCELLED).exists():
        warnings.append("Nothing is on the schedule for this job yet.")
    if stage.key == "invoiced" and not job.invoices.exclude(status="void").exists():
        warnings.append("No invoice exists for this job yet.")

    summary = f"Moved {job.job_number} to {stage.label}"
    if notes:
        summary += f" ({', '.join(notes)})"
    return {"job": job, "summary": summary, "warnings": warnings, "undo": undo, "from_stage": old_stage, "to_stage": stage}


def undo_move(payload):
    try:
        job = Job.objects.get(pk=payload["job"])
        from_stage = StageDefinition.objects.get(pk=payload["from_stage"])
        to_stage_id = payload["to_stage"]
        sold = payload["sold_at"]; done = payload["completed_at"]
        hist_id = payload.get("history_id")
    except (KeyError, TypeError, Job.DoesNotExist, StageDefinition.DoesNotExist):
        raise PipelineError("That change can no longer be undone.")
    from datetime import date
    try:
        sold_d = date.fromisoformat(sold) if sold else None
        done_d = date.fromisoformat(done) if done else None
    except (TypeError, ValueError):
        raise PipelineError("That change can no longer be undone.")
    with transaction.atomic():
        Job.objects.select_for_update().filter(pk=job.pk).first()          # r367: checked and changed under the job's lock, like move_job
        job.refresh_from_db()
        if job.stage_id != to_stage_id:
            raise PipelineError("This job has been moved again since, so that can't be undone automatically.")
        job.stage, job.sold_at, job.completed_at = from_stage, sold_d, done_d
        job.save()
        # The undone move never really happened, so drop its history row rather than log a reversal.
        if hist_id:
            JobStageHistory.objects.filter(pk=hist_id, job=job, to_stage_id=to_stage_id).delete()
    return job
