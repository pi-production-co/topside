"""Reports > Report builder (rules and fields in core/report_builder.py)."""

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import report_builder as rb, return_to
from .models import Employee, Prospect, SavedReport, Task

ASSIGNABLE = {"prospects": (Prospect, "prospect"), "tasks": (Task, "task")}      # r392: subjects whose Assigned to can be changed from the report


def allowed_subjects(user):
    can = lambda m: user.has_perm(f"core.view_{m}") or user.has_perm(f"core.change_{m}")      # noqa: E731
    return [k for k, v in rb.SUBJECTS.items() if can(v["perm"])]


def may_view(user):
    return bool(allowed_subjects(user))


def _row_link(subject, pk):
    if subject == "jobs":
        return reverse("job_overview", args=[pk])
    if subject == "customers":
        return reverse("customer_page", args=[pk])
    if subject == "invoices":
        return reverse("admin:core_invoice_change", args=[pk])
    if subject == "phases":                                         # r392: tasks, orders and phases used to open a prospect with their number
        from .models import JobPhase
        job_id = JobPhase.objects.filter(pk=pk).values_list("job_id", flat=True).first()
        return reverse("job_timeline", args=[job_id]) if job_id else ""
    model = {"estimates": "estimate", "prospects": "prospect", "tasks": "task", "orders": "materialorder"}[subject]
    return reverse(f"admin:core_{model}_change", args=[pk])


def _row_links(subject, pks):
    if subject == "phases":
        from .models import JobPhase
        jobs = dict(JobPhase.objects.filter(pk__in=pks).values_list("pk", "job_id"))
        return {pk: reverse("job_timeline", args=[jobs[pk]]) for pk in pks if pk in jobs}
    return {pk: _row_link(subject, pk) for pk in pks}


@never_cache
def report_page(request):
    ok = allowed_subjects(request.user)
    if not ok:
        raise PermissionDenied
    conf = rb.clean(request.GET)
    if conf["subject"] not in ok:
        conf = rb.clean({"subject": ok[0]})
    subject = conf["subject"]
    report = rb.build(conf)
    query = rb.to_query(conf)
    if request.GET.get("format") == "csv":
        resp = HttpResponse(rb.to_csv(report), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{subject}-report-{timezone.localdate():%Y%m%d}.csv"'
        return resp
    fields = report["fields"]
    people = list(Employee.objects.filter(active=True).order_by("name").values_list("pk", "name"))
    blanks = max(3 - len(conf["filters"]), 1)
    filter_rows = [{"field": f["field"], "op": f["op"], "value": f["value"]} for f in conf["filters"]] + [{"field": "", "op": "", "value": ""}] * blanks
    ops = {k: [{"key": a, "label": b} for a, b in rb.OPS[v["kind"]]] for k, v in fields.items() if not v.get("nofilter")}
    choices = {k: [{"key": a, "label": b} for a, b in v["choices"]()] for k, v in fields.items() if v["kind"] == "choice"}
    ctx = {
        **admin.site.each_context(request), "title": "Report builder", "r": report, "conf": conf, "subjects": [(k, rb.SUBJECTS[k]["label"]) for k in ok],
        "field_list": [(k, v["label"], v.get("nofilter", False), v.get("nocol", False)) for k, v in fields.items()], "filter_rows": filter_rows, "ops": ops, "choices": choices,
        "kinds": {k: v["kind"] for k, v in fields.items()}, "group_options": [(k, fields[k]["label"]) for k in report["spec"]["groups"]],
        "shown": report["rows"][:rb.MAX_SCREEN], "cols": [(k, fields[k]["label"]) for k in conf["cols"]],
        "csv_url": f"{reverse('report_builder')}?{query}&format=csv", "query": query,
        "saved": SavedReport.objects.filter(subject=subject).filter(Q(shared=True) | Q(owner=request.user)),
        "presets": [(n, f"{reverse('report_builder')}?{rb.preset_query(p, s)}") for n, s, p in rb.PRESETS if s in ok],
        "links": _row_links(subject, [r["pk"] for r in report["rows"][:rb.MAX_SCREEN]]),
        "assign_key": report["assign_key"], "can_assign": _can_assign(request.user, subject) and bool(report["assign_key"]),
        "assign_people": people, "assign_ids": {pk for pk, _ in people},
        "assign_cols": [i for i, k in enumerate(conf["cols"]) if k == report["assign_key"]],
        "group_label": fields[conf["group"]]["label"] if conf["group"] else "", "is_prospects": subject == "prospects", "can_more": len(report["rows"]) > rb.MAX_SCREEN,
    }
    return render(request, "core/report_builder.html", ctx)


@require_POST
def report_save(request):
    ok = allowed_subjects(request.user)
    conf = rb.clean(request.POST)
    name = (request.POST.get("name") or "").strip()[:120]
    if conf["subject"] not in ok:
        raise PermissionDenied
    if not name:
        messages.error(request, "Give the report a name to save it.")
    else:
        SavedReport.objects.create(name=name, subject=conf["subject"], query=rb.to_query(conf), owner=request.user, shared=request.POST.get("shared") == "1")
        messages.success(request, f'Saved "{name}".')
    return HttpResponseRedirect(f"{reverse('report_builder')}?{rb.to_query(conf)}")


@never_cache
def report_open(request, pk):
    rep = get_object_or_404(SavedReport, pk=pk)
    if rep.subject not in allowed_subjects(request.user) or not (rep.shared or rep.owner_id == request.user.pk):
        raise PermissionDenied
    return HttpResponseRedirect(f"{reverse('report_builder')}?{rep.query}")


@require_POST
def report_delete(request, pk):
    rep = get_object_or_404(SavedReport, pk=pk)
    if not (rep.owner_id == request.user.pk or request.user.is_superuser):
        raise PermissionDenied
    rep.delete()
    messages.success(request, "Report deleted.")
    return HttpResponseRedirect(reverse("report_builder"))


def _can_assign(user, subject):
    return subject in ASSIGNABLE and user.has_perm(f"core.change_{ASSIGNABLE[subject][1]}")


@require_POST
def report_assign(request):
    """r392: change who is assigned, from the report. One row (the dropdown in the Assigned to column, answered as JSON) or every ticked row
    (the "Assign ticked rows" bar, which comes back to the report).
    Each record is saved on its own (not a bulk update), so its own save rules run."""
    subject = request.POST.get("subject", "")
    if not _can_assign(request.user, subject):
        raise PermissionDenied
    model = ASSIGNABLE[subject][0]
    raw = request.POST.get("employee", "")
    emp = None
    if raw:
        emp = Employee.objects.filter(pk=raw if raw.isdigit() else 0, active=True).first()
        if emp is None:
            return JsonResponse({"ok": False, "error": "That person is not an active employee."}, status=400)
    ids = [int(x) for x in request.POST.getlist("pk") if x.isdigit()][:rb.MAX_SCREEN]
    n = 0
    for obj in model.objects.filter(pk__in=ids):
        if obj.assigned_to_id != (emp.pk if emp else None):
            obj.assigned_to = emp
            obj.save(update_fields=["assigned_to", "updated_at"])
            n += 1
    if request.POST.get("one"):
        return JsonResponse({"ok": True, "changed": n, "name": emp.name if emp else ""})
    who = emp.name if emp else "no one"
    if not ids:
        messages.warning(request, "Tick at least one row first.")
    else:
        messages.success(request, f"{n} assigned to {who}." if n else f"Those were already assigned to {who}.")
    back = return_to.clean(request, request.POST.get("next", "")) or reverse("report_builder")
    return HttpResponseRedirect(back)
