"""Show the Housecall Pro job number (1800-1, 235365) as the job number, instead of Topside's own J00123.

Topside still numbers every job J<id> when it is made; for jobs that came from Housecall Pro that number is swapped for the
Housecall Pro one. A job keeps its J number when the Housecall Pro number is missing, too long, or already used by another job
(job numbers have to be unique). New jobs made in Topside keep getting J numbers; old J numbers still find the job in search.
"""
from .models import Job

MAX = 20


def wanted(hcp_id):
    """The Housecall Pro number from a stored hcp_id (a ~date suffix marks a repeated number), or ''."""
    number = (hcp_id or "").split("~")[0].strip()
    return number if 0 < len(number) <= MAX else ""


def pick(hcp_id, taken):
    """The number a new job should get, or '' to keep the J number. `taken` is the set of job numbers in use; it is updated."""
    number = wanted(hcp_id)
    if not number or number in taken:
        return ""
    taken.add(number)
    return number


def plan():
    """Jobs whose number would change: a list of (job, new number). Order: oldest first, so a repeated number goes to the first job."""
    taken = set(Job.objects.exclude(job_number__startswith="J").exclude(job_number__isnull=True).values_list("job_number", flat=True))
    out = []
    for job in Job.objects.filter(hcp_id__gt="").order_by("pk"):
        number = wanted(job.hcp_id)
        if not number or job.job_number == number:
            continue
        if number in taken:
            continue
        taken.add(number)
        out.append((job, number))
    return out


def apply():
    """Change the numbers. Returns how many jobs changed."""
    changes = plan()
    jobs = []
    for job, number in changes:
        job.job_number = number
        jobs.append(job)
    Job.objects.bulk_update(jobs, ["job_number"], batch_size=500)
    return len(jobs)
