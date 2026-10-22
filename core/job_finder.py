"""Find a job by job number, customer name or address, for the 'start one from this page' cards (inspections, change orders, project timelines)."""
from django.db.models import Q

from . import myday
from .models import Job


def clean(q):
    return " ".join((q or "").split())[:80]


def search(q, limit=12):
    """[{'job', 'label'}] newest first; nothing for an empty search."""
    q = clean(q)
    if not q:
        return []
    jobs = (Job.objects.filter(Q(job_number__icontains=q) | Q(primary_contact__name__icontains=q) | Q(site__address__icontains=q))
            .select_related("primary_contact", "site").order_by("-id")[:limit])
    return [{"job": j, "label": myday.job_label(j)} for j in jobs]
