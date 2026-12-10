"""The read-only job overview page (see core/job_overview.py)."""
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone

from . import job_team, job_page, roof_pins, call_views, close_forecast, portal as portal_mod, send_link, change_orders as co_mod, checklists, daily_reports, intake_carry, jobkit, job_docs, deliveries, inspections as inspections_mod, phases as phases_mod, job_overview, job_status, links, material_lists, pay_apps, roles, tasks
from .models import Employee, Job, JobHold, JobPerson, Task
from .views import _availability_card


# The edit form's tabs (Unfold names a tab after its inline's prefix); a #name on the address opens that tab.
TABS = ("schedule_entries", "estimates", "invoices", "material_orders", "time_entries", "sub_work_orders", "notes")


def job_overview_page(request, pk):
    u = request.user
    if not (u.has_perm("core.view_job") or u.has_perm("core.change_job")):
        raise PermissionDenied
    job = get_object_or_404(Job.objects.select_related("site", "primary_contact", "stage", "sales_rep", "project_manager"), pk=pk)
    info = job_overview.build(job)
    site = job.site
    address = ", ".join(x for x in (site.address, site.city, " ".join(x for x in (site.state, site.zip_code) if x)) if x)
    can_edit = u.has_perm("core.change_job")
    c = job.primary_contact
    money = {k: f"${info['money'][k] / 100:,.2f}" for k in ("contract", "invoiced", "collected", "to_collect", "cost", "margin")}
    m = info["money"]   # v2 (r386): the share collected, for the bar on the money card
    m["collected_pct"] = min(100, max(0, round(100 * m["collected"] / m["contract"]))) if m.get("contract") else None
    sp = info["money"]["split"]
    split_fmt = {k: f"${sp[k] / 100:,.2f}" for k in ("materials", "subs", "labor", "fees")} if sp else {}
    bill_cost = _bill_cost(job) if roles.may_profit(u) else None
    inspections = inspections_mod.for_job(job) if inspections_mod.may_view(u, job) else []
    open_inspection = next((i for i in inspections if not i.completed_at), None)
    timeline = job_status.timeline(job)
    timeline_preview = job_status.timeline_preview(timeline)
    handoff = job_status.handoff_summary(job) if (u.has_perm("core.view_estimate") or u.has_perm("core.change_estimate")) else None
    if handoff and not material_lists.can_view(u, job):
        # Same gate as the "Open materials" link and the Materials card itself: don't say in words what that link already hides.
        handoff = {**handoff, "materials_state": None, "materials_text": ""}
    status = job_status.overview(job)
    edit_url = reverse("admin:core_job_change", args=[job.pk]) + "?edit=1"
    add_visit_url = reverse("admin:core_scheduleentry_add") + f"?job={job.pk}" if u.has_perm("core.add_scheduleentry") else ""
    if add_visit_url and job.work_type == job.WorkType.EMERGENCY:
        add_visit_url += "&kind=emergency"                    # r405: an emergency tarp job books its tarp visit: today, next half hour
    elif add_visit_url and job.work_type == job.WorkType.PMP:
        add_visit_url += "&kind=pmp"                          # r408: a PMP job books a PMP visit
    mat_orders = deliveries.job_orders(job) if deliveries.may_see(u) else []
    orders = mat_orders if deliveries.may_see(u) else (deliveries.job_orders(job) if job_page.may_see_materials(u, job) else [])
    task_card = _task_card(request, job)
    summary = job_page.summary(job, u, status=status, handoff=handoff, upcoming=info["upcoming"], edit_url=edit_url)
    attention = job_page.attention(job, u, status=status, handoff=handoff, orders=orders, tasks_on=task_card["tasks_on"],
                                   urls={"edit": edit_url, "add_visit": add_visit_url, "materials": reverse("material_page", args=[job.pk]), "timeline": reverse("job_timeline", args=[job.pk])})
    return render(request, "core/job_overview.html", {
        "summary": summary, "attention": attention, "roof_panel": roof_pins.can_view(u, job),
        "split_fmt": split_fmt, "bill_cost": bill_cost,
        **admin.site.each_context(request), "job": job, "info": info, "money_fmt": money, "phone_links": links.phone_html(c.phone), "email_link": links.email_html(c.email), "people": list(c.people.all()), "team": job_team.team(job), "team_roles": JobPerson.Role.choices, "team_people": list(Employee.objects.filter(active=True).order_by("name").values_list("pk", "name")) if can_edit else [],
        "address_link": links.maps_html(address), "address": address, "street": _street(site), "can_edit": can_edit, "can_call": bool(c.phone) and call_views.can_call(request),
        "edit_url": edit_url,
        "tab": {k: reverse("admin:core_job_change", args=[job.pk]) + "?edit=1#" + k for k in TABS},
        "list_url": reverse("admin:core_job_changelist"), "photos_url": reverse("job_photos", args=[job.pk]), "roof_url": reverse("roof_pins", args=[job.pk]), "roof": roof_pins.counts(job), "roofview": roof_pins.overview(job, u),
        "customer_url": reverse("customer_page", args=[job.primary_contact_id]),
        "avail": _availability_card(u, job=job),
        "add_visit_url": add_visit_url,
        "new_estimate_url": reverse("admin:core_estimate_add") + f"?job={job.pk}&version={info['next_estimate_version']}" if u.has_perm("core.add_estimate") else "",
        "new_invoice_url": reverse("invoice_new", args=[job.pk]) if u.has_perm("core.add_invoice") else "",
        "progress_ready": pay_apps.is_set_up(job),
        "may_open_invoices": u.has_perm("core.view_invoice") or u.has_perm("core.change_invoice"),
        "may_open_estimates": u.has_perm("core.change_estimate") or u.has_perm("core.view_estimate"),
        "may_print_estimates": u.has_perm("core.view_estimate") or u.has_perm("core.change_estimate"),
        "history_url": reverse("admin:core_changelog_changelist") + f"?job={job.pk}" if (u.is_superuser or u.has_perm("auth.add_user")) else "",
        "can_see_money": u.has_perm("core.view_invoice") or u.has_perm("core.change_invoice"), "can_see_costs": roles.may_profit(u),
        "kit_choices": [{"kit": k, "text": jobkit.describe(k), "match": k.job_type == job.job_type} for k in jobkit.kits_for(job)] if can_edit else [],
        "kit_uses": list(job.kit_uses.all()[:5]), "kit_parts": jobkit.PARTS, **job_docs.card(u, job), **daily_reports.card(u, job), "request_photos": intake_carry.pending_count(job) if job_docs.can_add(u, job) else 0,
        "checklist_rows": checklists.summaries(job), "checklist_templates": checklists.templates_for_picker() if checklists.can_add(u, job) else [],
        "materials": material_lists.summary(job) if material_lists.can_view(u, job) else None,
        "materials_url": reverse("material_page", args=[job.pk]),
        **task_card,
        "mat_orders": mat_orders, "phase_sum": phases_mod.summary(job), "inspections": inspections, "open_inspection": open_inspection, "can_inspect": inspections_mod.may_edit(u, job), "change_orders": co_mod.for_job(job) if co_mod.may_view(u) else [], "can_co": co_mod.may_edit(u), "co_added": co_mod.approved_total(job), "phase_edit": phases_mod.may_edit(u), "status": status, "timeline": timeline, "timeline_preview": timeline_preview, "can_hold": job_status.may_change(u), "guess": close_forecast.card(job, can_edit), "guess_levels": close_forecast.LEVELS, "guess_next": request.get_full_path(), "hold_reasons": JobHold.Reason.choices,
        "followup_employees": job_status.followup_owner_choices() if job_status.may_change(u) else [],
        "handoff": handoff,
        "may_assign_pm": u.has_perm("core.change_job"),
        **_portal_card(request, job),
        "title": job.name or job.job_number or "Job",
    })


def _task_card(request, job):
    """The Tasks card: this job's open tasks and the ones finished lately. Shown to anyone who may see or add tasks."""
    u = request.user
    on = tasks.may_see_all(u) or tasks.may_add(u)
    if not on:
        return {"tasks_on": False}
    today = timezone.localdate()
    b = tasks.buckets(tasks.open_and_recent(job.tasks.all()), today)
    rows = [t for k in ("overdue", "today", "soon", "later", "nodate", "done") for t in b[k]]
    return {"tasks_on": True, "task_rows": rows, "today": today, "task_can_add": tasks.may_add(u), "task_employees": tasks.employee_choices(),
            "finish_ids": {t.pk for t in rows if tasks.may_finish(u, t)}, "can_delete": u.has_perm("core.delete_task"), "can_change": u.has_perm("core.change_task"),
            "next": reverse("job_overview", args=[job.pk]) + "#jo-tasks", "task_default": job.project_manager_id or job.sales_rep_id, "task_repeat_choices": Task.Repeat.choices,
            "waiting": tasks.blocked_ids([t.pk for t in rows if not t.done_at])}


def _portal_card(request, job):
    """The Customer portal card: the one link, what it shows right now, and the send forms. Only for people who may edit the job."""
    if not request.user.has_perm("core.change_job"):
        return {"portal": None}
    on = bool(job.portal_token)
    return {"portal": {"on": on, "url": portal_mod.public_url(job, request), "shown": portal_mod.view(job) if on else None,
                       "sl": send_link.form_context("portal", job, request) if on else None}}


def _bill_cost(job):
    """Billed vs ordered for the Costs box (rules in core/job_bill_cost.py). None when no bills touch this job."""
    from . import job_bill_cost
    f = lambda c: f"${c / 100:,.2f}"
    rows = [{"po": r["order"].po_number or r["order"].pk, "supplier": r["order"].supplier.name, "ordered": f(r["ordered_cents"]),
             "billed": f(r["billed_cents"]) if r["billed"] else "not billed yet", "differs": r["billed"] and r["billed_cents"] != r["ordered_cents"]}
            for r in job_bill_cost.po_rows(job)]
    other = job_bill_cost.other_costs(job)
    if not other and not any(r["billed"] != "not billed yet" for r in rows):
        return None
    return {"rows": rows, "other": f(other) if other else ""}


def _street(site):
    """r400: the job's address from the street (core/streetview.py)."""
    from . import streetview
    return streetview.view_for(site, streetview.Budget(1))
