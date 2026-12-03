"""People on a job (add / take off, from the job page) and the job credit report. Rules and data in core/job_team.py (r394)."""
import csv
from datetime import date

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import job_team, roles
from .models import Employee, Job, JobPerson


def _back(job_id):
    return HttpResponseRedirect(reverse("job_overview", args=[job_id]) + "#jo-team")


@require_POST
def job_team_add(request, pk):
    if not request.user.has_perm("core.change_job"):
        raise PermissionDenied
    job = get_object_or_404(Job, pk=pk)
    emp = Employee.objects.filter(pk=request.POST.get("employee") or 0, active=True).first() if (request.POST.get("employee") or "").isdigit() else None
    role = request.POST.get("role", "")
    if emp is None or role not in job_team.ROLE_LABELS:
        messages.error(request, "Pick a person and a role.")
        return _back(job.pk)
    if any(t["employee_id"] == emp.pk and t["role"] == role for t in job_team.team(job)):
        messages.info(request, f"{emp.name} is already on this job as {job_team.ROLE_LABELS[role]}.")
        return _back(job.pk)
    JobPerson.objects.create(job=job, employee=emp, role=role, note=request.POST.get("note", "").strip()[:120])
    messages.success(request, f"{emp.name} added as {job_team.ROLE_LABELS[role]}.")
    return _back(job.pk)


@require_POST
def job_team_remove(request, pk):
    if not request.user.has_perm("core.change_job"):
        raise PermissionDenied
    p = get_object_or_404(JobPerson.objects.select_related("employee"), pk=pk)
    job_id = p.job_id
    messages.success(request, f"{p.employee.name} taken off this job as {p.get_role_display()}.")
    p.delete()
    return _back(job_id)


def _date(raw):
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def job_credit_page(request):
    """Reports > Job credit: who worked which jobs, by role, for jobs sold (or completed) in a period."""
    if not roles.sees_sales_report(request):
        raise PermissionDenied
    g = request.GET
    today = date.today()
    has_dates = "start" in g or "end" in g
    start = _date(g.get("start", "")) if has_dates else date(today.year, 1, 1)
    end = _date(g.get("end", "")) if has_dates else None
    basis = "completed" if g.get("basis") == "completed" else "sold"
    role = g.get("role", "") if g.get("role", "") in job_team.ROLE_LABELS else ""
    emp_raw = g.get("person", "")
    emp_id = int(emp_raw) if emp_raw.isdigit() else None
    data = job_team.credit(start=start, end=end, basis=basis, role=role, employee_id=emp_id)
    if g.get("format") == "csv":
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="job-credit-{today:%Y%m%d}.csv"'
        w = csv.writer(resp)
        w.writerow(["Person", "Role(s)", "Job number", "Customer", "Address", "Stage", "Sold" if basis == "sold" else "Completed", "Contract total"])
        for p in data["people"]:
            for r in p["rows"]:
                w.writerow([p["name"], r["roles"], r["job_number"], r["customer"], r["address"], r["stage"], r["date"].isoformat(), f"{r['contract_cents'] / 100:.2f}"])
        return resp
    for p in data["people"]:
        p["contract_fmt"] = f"${p['contract_cents'] / 100:,.0f}"
        p["role_list"] = [(job_team.ROLE_LABELS[k], n) for k, n in p["roles"].items() if n]
        for r in p["rows"]:
            r["contract_fmt"] = f"${r['contract_cents'] / 100:,.0f}"
            r["url"] = reverse("job_overview", args=[r["job_id"]])
    q = g.copy()
    q["format"] = "csv"
    return render(request, "core/job_credit.html", {
        **admin.site.each_context(request), "title": "Job credit", "data": data, "start": start, "end": end, "basis": basis, "role": role, "person": emp_id,
        "people_choices": Employee.objects.order_by("-active", "name").values_list("pk", "name"),
        "csv_url": f"{reverse('job_credit')}?{q.urlencode()}", "role_choices": job_team.ROLE_LABELS.items(),
    })
