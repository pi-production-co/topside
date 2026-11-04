"""
Request-form photos follow the customer onto their job (r274).

A possible customer can send up to 6 photos with the request form (r270); they live on the prospect. A prospect has no job yet, so when the first job is
made for the customer the pictures are COPIED onto it (the prospect keeps its own). Each picture is copied once: ProspectPhoto.copied_to remembers the
job file, so a second job, or pressing the button twice, never makes duplicates. The office can also press "Add the request-form photos" on the job's
Files card for jobs that already existed.
"""
import logging

from django.core.files.base import ContentFile

from .models import JobFile, ProspectPhoto

log = logging.getLogger(__name__)
TAG = "request form"
CAPTION = "Sent with the request form"


def pending(contact):
    """Request-form photos of this customer that are not on any job yet."""
    if contact is None:
        return ProspectPhoto.objects.none()
    return ProspectPhoto.objects.filter(prospect__converted_contact=contact, copied_to__isnull=True).select_related("prospect")


def pending_count(job):
    return pending(job.primary_contact).count() if job.primary_contact_id else 0


def copy_to_job(job, user=None):
    """Copy every waiting picture onto the job. Returns how many were copied. A picture that cannot be read is skipped (and logged)."""
    if not job.primary_contact_id:
        return 0
    made = 0
    for p in pending(job.primary_contact):
        try:
            with p.file.open("rb") as f:
                data = f.read()
            thumb = b""
            if p.thumb:
                with p.thumb.open("rb") as f:
                    thumb = f.read()
            name = p.file.name.rsplit("/", 1)[-1]
            row = JobFile(job=job, uploaded_by=user if getattr(user, "pk", None) else None, kind=JobFile.Kind.PHOTO, caption=CAPTION, tags=TAG, taken_at=p.created_at)
            row.file.save(name, ContentFile(data), save=False)
            if thumb:
                row.thumb.save(name, ContentFile(thumb), save=False)
            row.save()
            ProspectPhoto.objects.filter(pk=p.pk).update(copied_to=row)
            made += 1
        except Exception:                                   # a missing or unreadable file must never stop a job from being made
            log.exception("Could not copy request-form photo %s to job %s", p.pk, job.pk)
    return made


def job_created(sender, instance, created, **kwargs):
    """post_save on Job: the customer's first job gets their request-form photos."""
    if created and not kwargs.get("raw") and instance.primary_contact_id:
        try:
            copy_to_job(instance)
        except Exception:
            log.exception("Request-form photos for new job %s", instance.pk)
