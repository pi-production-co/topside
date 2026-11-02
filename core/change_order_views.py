"""Change order pages: the office's list and editor, the job page's start button, and the customer's approval page (rules in core/change_orders.py)."""
from decimal import Decimal

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import branding, change_orders as co_rules, esign, estimate_share, job_finder, myday, paper, send_link
from .models import ChangeOrder, Communication, Job

S = ChangeOrder.Status


def _log(request, co, text):
    admin.site._registry[ChangeOrder].log_change(request, co, text)


def _guard_view(request):
    if not co_rules.may_view(request.user):
        raise PermissionDenied


def _guard_edit(request):
    if not co_rules.may_edit(request.user):
        raise PermissionDenied


def _row(c):
    return {"co": c, "total": c.total_cents, "job_label": myday.job_label(c.job), "url": reverse("change_order_page", args=[c.pk])}


def change_order_list(request):
    _guard_view(request)
    show = request.GET.get("show", "open")
    qs = ChangeOrder.objects.select_related("job__primary_contact", "job__site").prefetch_related("lines").order_by("-created_at")
    if show == "open":
        qs = qs.filter(status__in=(S.DRAFT, S.SENT))
    elif show == "approved":
        qs = qs.filter(status=S.APPROVED)
    else:
        show = "all"
    rows = [_row(c) for c in qs[:300]]
    can_edit = co_rules.may_edit(request.user)
    q = job_finder.clean(request.GET.get("find"))
    found = [{**f, "start_url": reverse("change_order_new", args=[f["job"].pk])} for f in job_finder.search(q)] if can_edit else []
    ctx = {**admin.site.each_context(request), "title": "Change orders", "rows": rows, "show": show, "can_edit": can_edit, "find": q, "found": found}
    return render(request, "core/change_orders.html", ctx)


@require_POST
def change_order_new(request, pk):
    _guard_edit(request)
    job = get_object_or_404(Job, pk=pk)
    try:
        co = co_rules.create(job, request.POST.get("title", ""), request.user, request.POST.get("reason", ""))
    except co_rules.ChangeOrderError as exc:
        messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("job_overview", args=[job.pk]) + "#jo-change-orders")
    admin.site._registry[ChangeOrder].log_addition(request, co, [{"added": {}}])
    return HttpResponseRedirect(reverse("change_order_page", args=[co.pk]))


def change_order_page(request, pk):
    _guard_view(request)
    co = get_object_or_404(ChangeOrder.objects.select_related("job__primary_contact", "job__site"), pk=pk)
    can_edit = co_rules.may_edit(request.user)
    job = co.job
    lines = list(co.lines.all()) if co.pk else []
    ctx = {
        **admin.site.each_context(request), "title": f"Change order {co.number}", "co": co, "job": job, "job_label": myday.job_label(job), "can_edit": can_edit,
        "lines": lines or [None], "editable": co_rules.editable(co) and can_edit, "phases": [p for p in job.phases.all() if p.percent < 100],
        "tax_pct": (co.tax_rate * 100).normalize() if co.tax_rate else "0", "how": ChangeOrder.How.choices, "total": co.total_cents,
        "contract": job.contract_total_cents or 0, "after": (job.contract_total_cents or 0) + (0 if co.applied else co.total_cents),
        "public_url": request.build_absolute_uri(reverse("change_order_public", args=[co.share_token])) if co.share_token and co.status in (S.SENT, S.APPROVED, S.DECLINED) else "",
        "action_url": reverse("change_order_action", args=[co.pk]), "job_url": reverse("job_overview", args=[job.pk]),
        "sl": send_link.form_context("change_order", co, request) if can_edit and co.status in (S.DRAFT, S.SENT) and co.lines.exists() else None,
        "next_url": reverse("change_order_page", args=[co.pk]),
        "pay_apps_on": bool(job.sov_lines.exists()),
        "paper": {"letterhead": paper.letterhead(request), "date": paper.long_date(timezone.localdate(co.created_at)), **paper.job_blocks(job)},
    }
    return render(request, "core/change_order.html", ctx)


@require_POST
def change_order_action(request, pk):
    _guard_edit(request)
    co = get_object_or_404(ChangeOrder, pk=pk)
    act, post = request.POST.get("act", ""), request.POST
    back = HttpResponseRedirect(reverse("change_order_page", args=[co.pk]))
    try:
        if act == "save" or act == "send":
            lines = co_rules.parse_lines(post.getlist("desc"), post.getlist("qty"), post.getlist("price"))
            co_rules.save(co, post.get("title", ""), post.get("reason", ""), post.get("tax", "0"), post.get("days", "0"), post.get("phase") or None, lines)
            _log(request, co, "Saved the change order.")
            if act == "save":
                messages.success(request, "Saved.")
            else:
                co_rules.make_live(co)
                _log(request, co, "Change order sent for approval (customer link is live).")
                messages.success(request, "The customer link is live. Copy it or send it below.")
        elif act == "live":
            co_rules.make_live(co)
            _log(request, co, "Change order sent for approval (customer link is live).")
            messages.success(request, "The customer link is live. Copy it or send it below.")
        elif act == "approve":
            name = post.get("name", "")
            co_rules.approve(co, post.get("how", ""), name, user=request.user)
            _log(request, co, f"Change order approved ({dict(ChangeOrder.How.choices).get(post.get('how'), '')}).")
            messages.success(request, "Recorded as approved. The contract total is updated.")
        elif act == "decline":
            co = ChangeOrder.objects.get(pk=co.pk)
            if co.status == S.DRAFT:
                co_rules.make_live(co)
            co_rules.decline(co, post.get("reason", ""))
            _log(request, co, "Change order recorded as declined.")
            messages.success(request, "Recorded as declined.")
        elif act == "reopen":
            co_rules.reopen(co)
            _log(request, co, "Change order moved back to draft.")
            messages.success(request, "Back to draft. The old customer link no longer works until you send it again.")
        elif act == "void":
            co_rules.void(co)
            _log(request, co, "Change order voided.")
            messages.success(request, "Voided.")
        elif act == "newlink":
            if co.status not in (S.SENT, S.APPROVED):
                raise co_rules.ChangeOrderError("There is no live link to replace.")
            co_rules.new_token(co)
            _log(request, co, "Customer link replaced for the change order.")
            messages.success(request, "New link made. The old link no longer works.")
        else:
            messages.error(request, "That button was not understood.")
    except co_rules.ChangeOrderError as exc:
        messages.error(request, str(exc))
    return back


# --------------------------------------------------------------------------
# The customer's page (no login: the long random address is the key)
# --------------------------------------------------------------------------
def _public(request, response):
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Referrer-Policy"] = "same-origin"
    return response


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def change_order_public(request, token):
    brand = branding.current(request)
    co = co_rules.find(token)
    if co is None:
        company = "" if branding.is_stock_name(brand.company_name) else brand.company_name.strip()
        return _public(request, render(request, "core/change_order_public.html", {"gone": True, "company": company, "phone": brand.company_phone,
                                                                                   "color": brand.primary_color or branding.STOCK_COLOR}, status=404))
    if request.method == "POST":
        ip = estimate_share.client_ip(request)
        act = request.POST.get("action")
        try:
            if act == "approve":
                sign = esign.read_post(request.POST, request, brand.require_signature)
                co_rules.approve(co, ChangeOrder.How.ONLINE, request.POST.get("name"), ip=ip, agreed=request.POST.get("agree") == "1")
                if sign:
                    esign.record(ChangeOrder.objects.get(pk=co.pk), " ".join(str(request.POST.get("name") or "").split())[:co_rules.NAME_MAX], sign, ip=ip, brand=brand)
                co_rules.notify(co, "approved")
                messages.success(request, "Thank you! Your approval was received. We'll add this work to the schedule.")
            elif act == "decline":
                co_rules.decline(co, request.POST.get("reason", ""), ip=ip)
                co_rules.notify(co, "declined")
                messages.success(request, "Thank you for letting us know.")
            else:
                messages.error(request, "That button was not understood.")
        except (co_rules.ChangeOrderError, esign.SignError) as exc:
            messages.error(request, str(exc))
        return _public(request, HttpResponseRedirect(reverse("change_order_public", args=[token])))
    job = co.job
    total = co.total_cents if not co.applied else (co.approved_total_cents or co.total_cents)
    ctx = {
        "gone": False, "co": co, "company": branding.site_title(request), "phone": brand.company_phone, "color": brand.primary_color or branding.STOCK_COLOR,
        "logo": branding._url(brand.logo), "address": job.site.address, "lines": list(co.lines.all()), "subtotal": co.subtotal_cents, "tax": co.tax_cents,
        "tax_pct": (co.tax_rate * 100).normalize() if co.tax_rate else "", "total": total, "customer": job.primary_contact.name,
        "before": co_rules.original_contract(job) + sum(c.approved_total_cents or 0 for c in job.change_orders.filter(status=S.APPROVED, applied=True, number__lt=co.number)),
        "approved": co.status == S.APPROVED, "declined": co.status == S.DECLINED, "waiting": co.status == S.SENT,
        "decided": estimate_share._when(co.decided_at), "flash": list(messages.get_messages(request)), "token": token, "require_signature": brand.require_signature,
    }
    ctx["after"] = ctx["before"] + total
    return _public(request, render(request, "core/change_order_public.html", ctx))
