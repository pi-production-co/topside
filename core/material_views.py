"""Material list pages: a job's list (office edits and checks off, crews read), printing (rules in core/material_lists.py)."""
import json

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import branding, material_lists as ml_rules, myday
from .models import Job, MaterialListItem, MaterialTemplate, PriceBookItem


def _fail(message, status=400):
    return JsonResponse({"ok": False, "error": message}, status=status)


def _log(request, job, text):
    admin.site._registry[Job].log_change(request, job, text)


def _address(job):
    s = job.site
    return ", ".join(x for x in (s.address, s.city, " ".join(x for x in (s.state, s.zip_code) if x)) if x)


def _back(request, job):
    u = request.user
    return reverse("job_overview", args=[job.pk]) if (u.has_perm("core.view_job") or u.has_perm("core.change_job")) else reverse("myday")


def _job_or_403(request, job_pk, edit=False):
    job = get_object_or_404(Job.objects.select_related("site", "primary_contact"), pk=job_pk)
    if edit:
        if not ml_rules.can_edit(request.user):
            raise PermissionDenied
    elif not ml_rules.can_view(request.user, job):
        raise PermissionDenied
    return job


@never_cache
def material_page(request, job_pk):
    job = _job_or_403(request, job_pk)
    ml = ml_rules.get_list(job)
    u = request.user
    can_edit = ml_rules.can_edit(u)
    p = ml_rules.progress(ml)
    est = ml_rules.estimate_for_materials(job) if can_edit else None
    ctx = {
        **admin.site.each_context(request), "title": "Materials", "job": job, "job_label": myday.job_label(job), "address": _address(job), "ml": ml,
        "rows": ml_rules.rows(ml) if ml else [], "progress": p, "can_edit": can_edit, "can_check": ml_rules.can_check(u),
        "back_url": _back(request, job), "templates": list(MaterialTemplate.objects.filter(active=True)) if can_edit else [],
        "price_items": list(PriceBookItem.objects.filter(active=True, category__in=ml_rules.MATERIAL_CATEGORIES).order_by("category", "name")) if can_edit else [],
        "has_estimate": bool(est), "save_url": reverse("material_save", args=[job.pk]), "template_url": reverse("material_from_template", args=[job.pk]),
        "orders": list(job.material_orders.select_related("supplier").order_by("-pk")) if ml_rules.can_see_orders(u) else [],
        "can_order": ml_rules.can_order(u) and bool(ml and ml_rules.unordered(ml)), "can_change_orders": ml_rules.can_change_orders(u),
        "order_new_url": reverse("order_new", args=[job.pk]),
        "estimate_url": reverse("material_from_estimate", args=[job.pk]), "tick_url": reverse("material_tick"), "print_url": reverse("material_print", args=[job.pk]),
    }
    return render(request, "core/materials.html", ctx)


@require_POST
def material_save(request, job_pk):
    job = _job_or_403(request, job_pk, edit=True)
    ml = ml_rules.get_or_create_list(job)
    post = request.POST
    ml.shingle_color = post.get("shingle_color", "").strip()[:100]
    ml.fixture_color = post.get("fixture_color", "").strip()[:100]
    ml.delivery_note = post.get("delivery_note", "").strip()[:300]
    ml.save()
    errors = []
    for item in list(ml.items.all()):
        k = str(item.pk)
        if f"desc_{k}" not in post:
            continue                                            # that row was not on the page that was sent
        if post.get(f"del_{k}"):
            item.delete()
            continue
        desc = post.get(f"desc_{k}", "").strip()[:300]
        qty = ml_rules.parse_qty(post.get(f"qty_{k}"))
        if not desc:
            errors.append("An item with no description was left as it was.")
        else:
            item.description = desc
        if qty is None:
            errors.append(f'"{item.description}": the quantity must be a number.')
        else:
            item.quantity = qty
        item.unit = post.get(f"unit_{k}", "").strip()[:20]
        item.note = post.get(f"note_{k}", "").strip()[:200]
        item.save()
    new_pb = PriceBookItem.objects.filter(pk=post.get("new_pb") or 0).first()
    new_desc = post.get("new_desc", "").strip()
    if new_desc or new_pb:
        qty = ml_rules.parse_qty(post.get("new_qty") or "1")
        if qty is None:
            errors.append("The new item's quantity must be a number, so it was not added.")
        else:
            try:
                ml_rules.add_item(ml, new_desc, qty, post.get("new_unit", ""), post.get("new_note", ""), new_pb)
            except ml_rules.MaterialListError as exc:
                errors.append(str(exc))
    for e in errors:
        messages.error(request, e)
    if not errors:
        messages.success(request, "Material list saved.")
    _log(request, job, "Updated the material list.")
    return HttpResponseRedirect(reverse("material_page", args=[job.pk]))


@require_POST
def material_from_template(request, job_pk):
    job = _job_or_403(request, job_pk, edit=True)
    tpl = MaterialTemplate.objects.filter(pk=request.POST.get("template") or 0).first()
    if not tpl:
        messages.error(request, "Pick a template first.")
    else:
        try:
            _, n = ml_rules.add_from_template(job, tpl)
        except ml_rules.MaterialListError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f'Added {n} items from "{tpl.name}". Fill in the colors and adjust the quantities.')
            _log(request, job, f'Started the material list from "{tpl.name}".')
    return HttpResponseRedirect(reverse("material_page", args=[job.pk]))


@require_POST
def material_from_estimate(request, job_pk):
    job = _job_or_403(request, job_pk, edit=True)
    try:
        _, n, est = ml_rules.add_from_estimate(job)
    except ml_rules.MaterialListError as exc:
        messages.error(request, str(exc))
    else:
        if n:
            messages.success(request, f"Added {n} items from estimate v{est.version}. Check the quantities.")
            _log(request, job, f"Added {n} materials from estimate v{est.version}.")
        else:
            messages.info(request, "Everything on the estimate is already on the list.")
    return HttpResponseRedirect(reverse("material_page", args=[job.pk]))


@require_POST
def material_tick(request):
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("checked"), bool):
        return _fail("The request was not understood. Refresh the page and try again.")
    item = MaterialListItem.objects.select_related("material_list__job").filter(pk=data.get("item") or 0).first() if str(data.get("item", "")).isdigit() else None
    if not item:
        return _fail("That item was not found. Refresh the page.")
    if not ml_rules.can_check(request.user):
        return _fail("Only the office can check items off.", 403)
    p = ml_rules.check(item, data["checked"], request.user)
    item.refresh_from_db()
    who = (item.checked_by.get_full_name() or item.checked_by.get_username()) if item.checked_by_id else ""
    t = timezone.localtime(item.checked_at) if item.checked_at else None
    when = f"{t:%b} {t.day} {t.hour % 12 or 12}:{t:%M} {'AM' if t.hour < 12 else 'PM'}" if t else ""
    _log(request, item.material_list.job, f'Materials: {item.description} - {"checked off" if item.checked else "unchecked"}.')
    return JsonResponse({"ok": True, "checked": item.checked, "who": who, "when": when, "progress": p})


@never_cache
def material_print(request, job_pk):
    """A clean printed copy of the list (for the warehouse or the truck)."""
    job = _job_or_403(request, job_pk)
    ml = ml_rules.get_list(job)
    today = timezone.localdate()
    return render(request, "core/materials_print.html", {
        "company": branding.site_title(request), "job": job, "job_label": myday.job_label(job), "address": _address(job), "customer": job.primary_contact.name,
        "ml": ml, "rows": ml_rules.rows(ml) if ml else [], "progress": ml_rules.progress(ml), "date_line": f"{today:%B} {today.day}, {today.year}",
        "back_url": reverse("material_page", args=[job.pk]),
    })
