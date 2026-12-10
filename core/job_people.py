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
from django.db.models import Case, IntegerField, Q, When

from .models import Job, ScheduleEntry

CLOSED_KEYS = {"paid", "warranty", "lost", "closed_out"}
WORK_KINDS = (ScheduleEntry.Kind.TEAROFF, ScheduleEntry.Kind.INSTALL, ScheduleEntry.Kind.CLEANUP,
              ScheduleEntry.Kind.WALKTHROUGH, ScheduleEntry.Kind.PUNCH_LIST, ScheduleEntry.Kind.PMP, ScheduleEntry.Kind.EMERGENCY)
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
    """(number of jobs with a gap, customer names in the same order gaps() lists them) for the dashboard's Needs-attention list.
    Done in the database: the dashboard opens all day, and loading every open job just to count them was its slowest part."""
    unstaffed = ScheduleEntry.objects.filter(kind__in=WORK_KINDS, status__in=LIVE_STATUSES, assigned_crew__isnull=True,
                                             assigned_subcontractor__isnull=True, employees__isnull=True).values("job_id")
    rows = list(_open_jobs().filter(Q(sales_rep__isnull=True) | Q(sold_at__isnull=False, project_manager__isnull=True) | Q(pk__in=unstaffed))
                .annotate(no_rep=Case(When(sales_rep__isnull=True, then=1), default=0, output_field=IntegerField()),
                          no_pm=Case(When(sold_at__isnull=False, project_manager__isnull=True, then=1), default=0, output_field=IntegerField()),
                          no_crew=Case(When(pk__in=unstaffed, then=1), default=0, output_field=IntegerField()))
                .values_list("pk", "primary_contact__name", "no_rep", "no_pm", "no_crew"))
    rows.sort(key=lambda r: (-(r[2] + r[3] + r[4]), r[0]))
    return len(rows), [r[1] for r in rows]
