"""Setup > New lead alerts (rules in core/lead_alerts.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import estimates, lead_alerts, sms
from .models import Employee, Prospect


def can_manage(request):
    return request.user.has_perm("core.change_leadalertsettings")


def _staff_emp(request):
    return Employee.objects.filter(user=request.user, active=True).first()


@never_cache
def alerts_page(request):
    if not can_manage(request):
        raise PermissionDenied
    s = lead_alerts.LeadAlertSettings.current()
    staff = list(Employee.objects.filter(active=True).order_by("name"))
    if request.method == "POST":
        if request.POST.get("test"):
            me = _staff_emp(request)
            if not me:
                messages.error(request, "Your login is not linked to an employee record, so there is no phone or email to test with.")
            else:
                demo = Prospect(name="Sam Rivera", phone="(501) 555-0100", city="Conway", state="AR", interest="insurance", created_at=timezone.now())
                subject, text, body = lead_alerts.message(demo)
                n = lead_alerts.deliver(me, "TEST: " + subject, "TEST: " + text, body, s)
                messages.success(request, f"Sent a test to you ({n} message{'s' if n != 1 else ''}).") if n else messages.warning(
                    request, "Nothing could be sent to you. Check your phone or email on your employee record, and that texting or email is set up on the server.")
            return HttpResponseRedirect(reverse("lead_alerts"))
        was = s.enabled
        s.enabled = bool(request.POST.get("enabled"))
        s.by_text, s.by_email = bool(request.POST.get("by_text")), bool(request.POST.get("by_email"))
        try:
            s.nudge_minutes = max(0, min(int(request.POST.get("nudge_minutes") or 0), 1440))
        except ValueError:
            s.nudge_minutes = 30
        if s.enabled and not was:
            s.enabled_on = timezone.now()
        s.save()
        s.route_enabled = bool(request.POST.get("route_enabled"))
        s.route_to.set(Employee.objects.filter(pk__in=[int(v) for v in request.POST.getlist("route_to") if v.isdigit()], active=True))
        s.watchers.set(Employee.objects.filter(pk__in=[int(v) for v in request.POST.getlist("watchers") if v.isdigit()], active=True))
        messages.success(request, "Saved.")
        return HttpResponseRedirect(reverse("lead_alerts"))
    ctx = {**admin.site.each_context(request), "title": "New lead alerts", "s": s, "staff": staff, "watching": set(s.watchers.values_list("pk", flat=True)), "routing": set(s.route_to.values_list("pk", flat=True)),
           "text_ready": sms.configured(), "email_ready": estimates.email_ready()}
    return render(request, "core/lead_alerts.html", ctx)
