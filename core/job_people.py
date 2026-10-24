"""
Jobs missing people: open jobs that have no estimator, no project manager, or work booked with nobody on it.
Pure data layer (no HTML) so it can be unit-tested; the page is core/job_people_views.py.

Rules (kept deliberately simple, so nobody has to guess why a job is on the list):
* Open jobs only: anything in Paid, Warranty or Lost is left alone. PMP jobs (maintenance plans) are left out too.
* No estimator: every open job needs one (the job's "Estimator" box).
* No project manager: needed once the job is sold (it has a sold date).
* Nobody on the work: a tear-off, install, cleanup, walkthrough or punch-list visit that is not done or cancelled and has no crew,
  no subcontractor and no named people. Estimate appointments, inspections and deliveries do not count.
"""
from .models import Job, ScheduleEntry

CLOSED_KEYS = {"paid", "warranty", "lost"}
WORK_KINDS = (ScheduleEntry.Kind.TEAROFF, ScheduleEntry.Kind.INSTALL, ScheduleEntry.Kind.CLEANUP,
              ScheduleEntry.Kind.WALKTHROUGH, ScheduleEntry.Kind.PUNCH_LIST)
LIVE_STATUSES = (ScheduleEntry.Status.PLANNED, ScheduleEntry.Status.CONFIRMED, ScheduleEntry.Status.IN_PROGRESS)

LABELS = {"estimator": "No estimator", "pm": "No project manager", "crew": "Work booked with nobody on it"}


def _open_jobs():
    return Job.objects.exclude(stage__key__in=CLOSED_KEYS).exclude(job_type=Job.JobType.PMP)


def gaps():
    """[{job, missing: [keys], visits: n}] for every open job with at least one gap, most gaps first, then oldest job first."""
    jobs = list(_open_jobs().select_related("primary_contact", "site", "stage", "sales_rep", "project_manager"))
    unstaffed = {}
    for jid in ScheduleEntry.objects.filter(kind__in=WORK_KINDS, status__in=LIVE_STATUSES, assigned_crew__isnull=True,
                                            assigned_subcontractor__isnull=True, employees__isnull=True,
                                            job__in=[j.pk for j in jobs]).values_list("job_id", flat=True):
        unstaffed[jid] = unstaffed.get(jid, 0) + 1
    rows = []
    for j in jobs:
        missing = []
        if not j.sales_rep_id:
            missing.append("estimator")
        if j.sold_at and not j.project_manager_id:
            missing.append("pm")
        if j.pk in unstaffed:
            missing.append("crew")
        if missing:
            rows.append({"job": j, "missing": missing, "labels": [LABELS[k] for k in missing], "visits": unstaffed.get(j.pk, 0)})
    rows.sort(key=lambda r: (-len(r["missing"]), r["job"].pk))
    return rows


def attention_counts():
    """(number of jobs with a gap, a few customer names) for the dashboard's Needs-attention list."""
    rows = gaps()
    return len(rows), [r["job"].primary_contact.name for r in rows]
