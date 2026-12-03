"""
Everyone who worked on a job, and the credit report built from it (r394).

A job already names its Estimator and Project manager, and each inspection names its inspector. JobPerson adds anyone else, by role (a site inspector,
the service tech, a second estimator). Nothing is copied: the team is read from all four places each time, so changing the job's Estimator changes the
team too.

Rules:
  * One line per person per role. Sam as Estimator on the job and again as a hand-added Estimator is one line.
  * Credit: a job counts once per person per role, and once per person in that person's job count and contract total, however many roles they had.
  * The credit report picks jobs by the date they were sold (or completed); jobs with no such date are left out of a dated report.
Pure data layer (no HTML) so it can be tested; the pages are core/job_team_views.py.
"""
from collections import defaultdict

from .models import Inspection, Job, JobPerson

ROLE_LABELS = dict(JobPerson.Role.choices)
ROLE_ORDER = [k for k, _ in JobPerson.Role.choices]
SOURCE_LABELS = {"job": "set on the job", "inspection": "did an inspection", "added": ""}


def _line(emp_id, name, role, source, person=None, note=""):
    return {"employee_id": emp_id, "name": name, "role": role, "role_label": ROLE_LABELS[role], "source": source, "source_label": SOURCE_LABELS[source],
            "person_id": person, "note": note}


def team(job):
    """The people on one job, main roles first: [{employee_id, name, role, role_label, source, person_id, note}, ...]."""
    lines, seen = [], set()

    def add(line):
        key = (line["employee_id"], line["role"])
        if key not in seen:
            seen.add(key)
            lines.append(line)

    if job.sales_rep_id:
        add(_line(job.sales_rep_id, job.sales_rep.name, "estimator", "job"))
    if job.project_manager_id:
        add(_line(job.project_manager_id, job.project_manager.name, "pm", "job"))
    for emp_id, name in Inspection.objects.filter(job=job, inspector__isnull=False).order_by("pk").values_list("inspector_id", "inspector__name"):
        add(_line(emp_id, name, "inspector", "inspection"))
    for p in JobPerson.objects.filter(job=job).select_related("employee"):
        add(_line(p.employee_id, p.employee.name, p.role, "added", person=p.pk, note=p.note))
    lines.sort(key=lambda x: ROLE_ORDER.index(x["role"]))
    return lines


def _pairs(job_ids):
    """(job_id, employee_id, role) for every way someone is on these jobs, without repeats."""
    out = set()
    jobs = Job.objects.filter(pk__in=job_ids)
    out.update((j, e, "estimator") for j, e in jobs.filter(sales_rep__isnull=False).values_list("pk", "sales_rep_id"))
    out.update((j, e, "pm") for j, e in jobs.filter(project_manager__isnull=False).values_list("pk", "project_manager_id"))
    out.update((j, e, "inspector") for j, e in Inspection.objects.filter(job_id__in=job_ids, inspector__isnull=False).values_list("job_id", "inspector_id"))
    out.update(JobPerson.objects.filter(job_id__in=job_ids).values_list("job_id", "employee_id", "role"))
    return out


def credit(start=None, end=None, basis="sold", role="", employee_id=None):
    """
    Who worked which jobs. basis "sold" or "completed" picks jobs by that date (between start and end, either may be None).
    Returns {"people": [{employee_id, name, jobs, contract_cents, roles: {role: n}, rows: [...]}, ...], "roles": [(key, label)], "job_count": n}.
    """
    from .models import Employee
    field = "completed_at" if basis == "completed" else "sold_at"
    jobs = Job.objects.filter(**{f"{field}__isnull": False})
    if start:
        jobs = jobs.filter(**{f"{field}__gte": start})
    if end:
        jobs = jobs.filter(**{f"{field}__lte": end})
    info = {j["pk"]: j for j in jobs.values("pk", "job_number", "name", "primary_contact__name", "site__address", "stage__label", "contract_total_cents", field)}
    pairs = [p for p in _pairs(list(info)) if (not role or p[2] == role) and (not employee_id or p[1] == employee_id)]
    names = dict(Employee.objects.filter(pk__in={e for _, e, _ in pairs}).values_list("pk", "name"))
    by_emp = defaultdict(lambda: {"jobs": set(), "roles": defaultdict(int), "rows": defaultdict(list)})
    for job_id, emp_id, r in pairs:
        b = by_emp[emp_id]
        b["jobs"].add(job_id)
        b["roles"][r] += 1
        b["rows"][job_id].append(r)
    people = []
    for emp_id, b in by_emp.items():
        rows = []
        for job_id in sorted(b["rows"], key=lambda j: (info[j][field], info[j]["job_number"] or ""), reverse=True):
            j = info[job_id]
            rows.append({"job_id": job_id, "job_number": j["job_number"] or "", "customer": j["primary_contact__name"], "address": j["site__address"], "stage": j["stage__label"],
                         "date": j[field], "contract_cents": j["contract_total_cents"] or 0,
                         "roles": ", ".join(ROLE_LABELS[r] for r in sorted(b["rows"][job_id], key=ROLE_ORDER.index))})
        people.append({"employee_id": emp_id, "name": names.get(emp_id, "?"), "jobs": len(b["jobs"]), "contract_cents": sum(r["contract_cents"] for r in rows),
                       "roles": {k: b["roles"].get(k, 0) for k in ROLE_ORDER}, "rows": rows})
    people.sort(key=lambda p: (-p["jobs"], p["name"]))
    return {"people": people, "roles": list(JobPerson.Role.choices), "job_count": len(info), "basis": basis}


def jobs_with(employee_id):
    """A filter (Q) for jobs this person is on in any role: for the report builder."""
    from django.db.models import Exists, OuterRef, Q
    return (Q(sales_rep_id=employee_id) | Q(project_manager_id=employee_id)
            | Q(Exists(Inspection.objects.filter(job=OuterRef("pk"), inspector_id=employee_id)))
            | Q(Exists(JobPerson.objects.filter(job=OuterRef("pk"), employee_id=employee_id))))
