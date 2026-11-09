"""Setup > QuickBooks connection: connect, reconnect, disconnect, and the log of what went wrong (see core/qbo_api.py). Owners only."""
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import branding, qbo_api, two_step
from .models import QboConnection, QboLog
from .roles import may_hcp_import


def _check(request):
    if not may_hcp_import(request.user):
        raise PermissionDenied


@never_cache
def qbo_connection(request):
    _check(request)
    conn = QboConnection.current()
    b = branding.current(request)
    ctx = {**admin.site.each_context(request), "title": "QuickBooks connection", "conn": conn, "configured": qbo_api.configured(),
           "environment": qbo_api.environment(), "demo": settings.DEMO_MODE, "two_step_on": two_step.is_on(request.user),
           "two_step_url": reverse("two_step"), "log_url": reverse("qbo_log"), "import_url": reverse("qbo_import"),
           "contact_name": b.company_name, "contact_email": b.company_email, "contact_phone": b.company_phone,
           "redirect": qbo_api.redirect_uri(request), "connected": conn.status == QboConnection.Status.CONNECTED}
    from .models import Job
    ctx["class_sources"] = QboConnection._meta.get_field("class_source").choices
    ctx["class_rows"] = [{"key": k, "label": label, "name": (conn.class_names or {}).get(k, "")} for k, label in Job.CustomerType.choices + Job.WorkType.choices]
    return render(request, "core/qbo_connection.html", ctx)


@require_POST
def qbo_connect(request):
    _check(request)
    if settings.DEMO_MODE:
        messages.error(request, "The demo copy never connects to a real QuickBooks.")
    elif not two_step.is_on(request.user):
        messages.error(request, "Turn on two-step sign-in for your own login first (Two-step sign-in in the sidebar). The person who connects QuickBooks must have it.")
    else:
        try:
            return HttpResponseRedirect(qbo_api.begin(request))
        except qbo_api.QboError as exc:
            messages.error(request, str(exc))
    return HttpResponseRedirect(reverse("qbo_connection"))


@never_cache
def qbo_callback(request):
    _check(request)
    if settings.DEMO_MODE:
        raise PermissionDenied
    try:
        conn = qbo_api.finish(request, request.user)
    except qbo_api.QboError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Connected to QuickBooks{' (' + conn.company_name + ')' if conn.company_name else ''}.")
    return HttpResponseRedirect(reverse("qbo_connection"))


@require_POST
def qbo_disconnect(request):
    _check(request)
    qbo_api.disconnect(QboConnection.current())
    messages.success(request, "Disconnected from QuickBooks. Topside no longer holds any QuickBooks login.")
    return HttpResponseRedirect(reverse("qbo_connection"))


@require_POST
def qbo_invoice_settings(request):
    """Owner settings for sending invoices to QuickBooks: on/off, item names, job naming, online paying."""
    _check(request)
    conn = QboConnection.current()
    clean = lambda key, default: " ".join(request.POST.get(key, "").split())[:100] or default
    conn.push_invoices = request.POST.get("push_invoices") == "1"
    conn.online_pay = request.POST.get("online_pay") == "1"
    conn.push_notes = request.POST.get("push_notes") == "1"
    conn.item_name = clean("item_name", "Services")
    conn.tax_item_name = clean("tax_item_name", "Sales tax")
    conn.job_label = clean("job_label", "Roofing")[:60]
    from .models import Job
    source = request.POST.get("class_source", "")
    conn.class_source = source if source in ("customer_type", "work_type") else ""
    values = Job.CustomerType.choices + Job.WorkType.choices
    conn.class_names = {k: " ".join(request.POST.get(f"class_{k}", "").split())[:100] for k, _ in values if request.POST.get(f"class_{k}", "").strip()}
    conn.save(update_fields=["push_invoices", "push_notes", "online_pay", "item_name", "tax_item_name", "job_label", "class_source", "class_names"])
    messages.success(request, "Saved. Invoices " + ("will now be sent to QuickBooks when they go to the customer." if conn.push_invoices else "are not being sent to QuickBooks."))
    return HttpResponseRedirect(reverse("qbo_connection"))


@require_POST
def qbo_cost_settings(request):
    """Owner settings for pulling job costs from QuickBooks: on/off and the words that sort a cost into materials or subs."""
    _check(request)
    conn = QboConnection.current()
    conn.pull_costs = request.POST.get("pull_costs") == "1"
    for key in ("cost_materials_words", "cost_subs_words"):
        words = ", ".join(w.strip() for w in request.POST.get(key, "").split(",") if w.strip())[:200]
        setattr(conn, key, words or QboConnection._meta.get_field(key).default)
    conn.save(update_fields=["pull_costs", "cost_materials_words", "cost_subs_words"])
    messages.success(request, "Saved. Job costs " + ("will be pulled from QuickBooks every morning." if conn.pull_costs else "are not being pulled from QuickBooks."))
    return HttpResponseRedirect(reverse("qbo_connection"))


@require_POST
def qbo_pull_costs(request):
    """Pull job costs from QuickBooks now (the same thing the daily run does)."""
    _check(request)
    from . import qbo_costs
    r = qbo_costs.pull()
    if r["ok"]:
        messages.success(request, f"Done. {r['jobs']} jobs had costs in QuickBooks; {r['updated']} updated" + (f", {r['left_alone']} left alone because their cost was entered by hand or imported." if r["left_alone"] else "."))
    else:
        messages.error(request, r["error"])
    return HttpResponseRedirect(reverse("qbo_connection"))


@require_POST
def qbo_send_notes(request):
    """Send the notes of every job that is already in QuickBooks (to catch up after turning notes on)."""
    from . import qbo_notes

    _check(request)
    if not qbo_notes.ready():
        messages.error(request, "Turn on 'Send job notes to QuickBooks' and save first.")
    else:
        sent, failed = qbo_notes.send_all()
        messages.success(request, f"Notes sent for {sent} job{'s' if sent != 1 else ''}." + (f" {failed} could not be sent; see the QuickBooks log." if failed else ""))
    return HttpResponseRedirect(reverse("qbo_connection"))


@never_cache
def qbo_log(request):
    _check(request)
    ctx = {**admin.site.each_context(request), "title": "QuickBooks log", "rows": QboLog.objects.all()[:200], "back": reverse("qbo_connection")}
    return render(request, "core/qbo_log.html", ctx)
