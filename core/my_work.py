"""
"My work": one page for the person who sells or manages jobs. It shows only their own jobs, the ones where the
login's employee is the sales rep or the project manager: open jobs by stage, visits coming up this week,
estimates waiting on an answer, invoices still owed, and what they sold this month. Each part appears only if the
login may see that kind of record. Pure data layer (no HTML) so it can be unit-tested.
"""
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from . import estimates, followups, myday
from .models import Estimate, Invoice, Job, ScheduleEntry

DONE_STAGES = ("lost", "complete", "invoiced", "paid", "closed_out")
LIVE_VISITS = (ScheduleEntry.Status.PLANNED, ScheduleEntry.Status.CONFIRMED, ScheduleEntry.Status.IN_PROGRESS)
MAX_JOBS = 40
VISIT_DAYS = 7


def sees_my_work(request):
    """Sidebar rule: people with an employee record who may see jobs."""
    u = request.user
    return myday.employee_for(u) is not None and (u.has_perm("core.view_job") or u.has_perm("core.change_job"))


def mine(emp):
    return Job.objects.filter(Q(sales_rep=emp) | Q(project_manager=emp))


def _role(job, emp):
    both = job.sales_rep_id == emp.pk and job.project_manager_id == emp.pk
    return "Estimator and PM" if both else "Estimator" if job.sales_rep_id == emp.pk else "PM"


def build(emp, *, jobs=True, schedule=False, estimates_on=False, money=False, now=None):
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    out = {"jobs": None, "visits": None, "waiting": None, "unpaid": None, "won": None}
    base = mine(emp).select_related("stage", "primary_contact", "site")

    if jobs:
        open_jobs = list(base.exclude(stage__key__in=DONE_STAGES).order_by("stage__sort_order", "-updated_at"))
        nxt = {}
        for e in ScheduleEntry.objects.filter(job__in=[j.pk for j in open_jobs], status__in=LIVE_VISITS, starts_at__gte=now).order_by("-starts_at"):
            nxt[e.job_id] = e.starts_at
        stages = {}
        for j in open_jobs:
            stages[j.stage.label] = stages.get(j.stage.label, 0) + 1
        out["jobs"] = {
            "n": len(open_jobs), "stages": list(stages.items()), "shown": min(len(open_jobs), MAX_JOBS),
            "rows": [{"id": j.pk, "number": j.job_number or "", "customer": j.primary_contact.name, "address": j.site.address,
                      "stage": j.stage.label, "role": _role(j, emp), "total": estimates.money(j.contract_total_cents) if j.contract_total_cents else "",
                      "next_visit": timezone.localtime(nxt[j.pk]) if j.pk in nxt else None} for j in open_jobs[:MAX_JOBS]],
        }

    if schedule:
        end = now + timedelta(days=VISIT_DAYS)
        qs = ScheduleEntry.objects.filter(job__in=base.values("pk"), status__in=LIVE_VISITS, starts_at__gte=now - timedelta(hours=12), starts_at__lte=end) \
            .select_related("job__primary_contact", "job__site", "assigned_crew", "assigned_subcontractor").order_by("starts_at")
        out["visits"] = [{"id": e.pk, "job_id": e.job_id, "when": timezone.localtime(e.starts_at), "kind": e.get_kind_display(),
                          "customer": e.job.primary_contact.name, "address": e.job.site.address,
                          "who": e.assigned_crew.name if e.assigned_crew_id else e.assigned_subcontractor.company if e.assigned_subcontractor_id else "Not assigned"}
                         for e in qs]

    if estimates_on:
        rows = [r for r in followups.due(0, now) if r["job"].sales_rep_id == emp.pk]
        out["waiting"] = [{"estimate_id": r["estimate"].pk, "job_id": r["job"].pk, "number": r["number"], "customer": r["customer"], "address": r["address"],
                           "total": r["total"], "sent_days": r["sent_days"], "opened": r["opened"], "due": r["since_touch"] >= followups.DEFAULT_DAYS}
                          for r in rows]
        month_start = timezone.localtime(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        won = Estimate.objects.filter(job__sales_rep=emp, status=Estimate.Status.ACCEPTED, accepted_at__gte=month_start)
        out["won"] = {"n": won.count(), "value": estimates.money(sum(e.accepted_total_cents or e.total_cents for e in won))}

    if money:
        rows = []
        for inv in Invoice.objects.filter(job__in=base.values("pk"), status=Invoice.Status.SENT).select_related("job__primary_contact", "job__site").prefetch_related("lines", "payments"):
            bal = inv.balance_cents
            if bal <= 0:
                continue
            late = (today - inv.due_date).days if inv.due_date and inv.due_date < today else 0
            rows.append({"id": inv.pk, "job_id": inv.job_id, "number": f"INV-{inv.pk:04d}", "customer": inv.job.primary_contact.name,
                         "address": inv.job.site.address, "balance_cents": bal, "balance": estimates.money(bal), "days_late": late})
        rows.sort(key=lambda r: (-r["days_late"], -r["balance_cents"]))
        out["unpaid"] = {"rows": rows, "total": estimates.money(sum(r["balance_cents"] for r in rows))}
    return out
