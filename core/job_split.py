"""Split one day of a job back out into a job of its own (Housecall Pro segments are merged into days by core/job_merge.py).

Used when a segment was really separate work (a repeat service) and got merged. The day's visit, its notes, its photos and
its logged hours move to the new job. Money does not move by itself: estimates, invoices and payments stay on the original
job, and the new job's price is whatever the person types (default $0), so check both totals afterwards.
"""
from django.db import transaction

from . import job_numbers
from .job_merge import number_of
from .models import Job, JobFile, JobStageHistory, Note, ScheduleEntry, TimeEntry


class CannotSplit(Exception):
    """The reason, in words the person can read."""


def check(job, visit):
    """Raise CannotSplit unless this visit can leave this job."""
    if visit.job_id != job.pk:
        raise CannotSplit("That day is not part of this job.")
    if not visit.hcp_ref:
        raise CannotSplit("This day has no Housecall Pro number, so it cannot be told apart from the job itself.")
    if visit.hcp_ref == number_of(job):
        raise CannotSplit("That is the job's own first day. Split off a later day instead.")
    if ScheduleEntry.objects.filter(job=job).exclude(pk=visit.pk).count() < 1:
        raise CannotSplit("A job has to keep at least one day.")


def split(job_id, visit_id, total_cents=0, user=None):
    """Make a new job from one day. Returns the new Job."""
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job_id)
        visit = ScheduleEntry.objects.select_for_update().get(pk=visit_id)
        check(job, visit)
        ref = visit.hcp_ref
        taken = set(Job.objects.filter(job_number=ref).values_list("job_number", flat=True))
        new = Job(site=job.site, primary_contact=job.primary_contact, job_type=job.job_type, stage=job.stage, sales_rep=job.sales_rep,
                  project_manager=job.project_manager, lead_source=job.lead_source, sold_at=job.sold_at, completed_at=job.completed_at,
                  contract_total_cents=max(int(total_cents or 0), 0), hcp_id=ref if not Job.objects.filter(hcp_id=ref).exists() else "",
                  job_number=job_numbers.pick(ref, taken) or None)
        new.save()
        JobStageHistory.objects.create(job=new, to_stage=new.stage, changed_by=user)
        ScheduleEntry.objects.filter(pk=visit.pk).update(job=new, hcp_ref="")
        Note.objects.filter(job=job, visit_id=visit.pk).update(job=new)
        JobFile.objects.filter(job=job, visit_id=visit.pk).update(job=new)
        TimeEntry.objects.filter(job=job, schedule_entry_id=visit.pk).update(job=new)
        Note.objects.create(job=new, author=user, visit=None, body=f"Split out of job {job.job_number} (Housecall Pro job {ref}). Estimates, invoices and payments stayed on that job.")
        Note.objects.create(job=job, author=user, visit=None, body=f"Day {ref} was split out into its own job, {new.job_number}. Check this job's total.")
    return new
