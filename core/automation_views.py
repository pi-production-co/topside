"""Setup > Automations: "when this happens, do that" rules (rules in core/workflows.py)."""
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import workflows
from .models import Employee, Snippet, StageDefinition, Workflow, WorkflowRun


def can_manage(request):
    return request.user.has_perm("core.change_leadsequence")


def _guard(request):
    if not can_manage(request):
        raise PermissionDenied


@never_cache
def automations_page(request):
    _guard(request)
    rules = list(Workflow.objects.select_related("employee", "snippet", "stage"))
    from datetime import timedelta
    since = timezone.now() - timedelta(days=30)
    for r in rules:
        r.sentence = workflows.describe(r)
        r.done_30 = r.runs.filter(result="done", ran_at__gte=since).count()
    runs = WorkflowRun.objects.select_related("workflow")[:30]
    ctx = {**admin.site.each_context(request), "title": "Automations", "rules": rules, "runs": runs}
    return render(request, "core/automations.html", ctx)


def _form_ctx(request, wf, error=""):
    return {**admin.site.each_context(request), "title": "Automation" if wf.pk else "New automation", "wf": wf, "error": error,
            "triggers": Workflow.TRIGGERS, "actions": Workflow.ACTIONS, "stages": StageDefinition.objects.all(),
            "staff": Employee.objects.filter(active=True).order_by("name"), "emails": Snippet.objects.filter(active=True, kind="email").order_by("name"),
            "job_triggers": workflows.JOB_TRIGGERS}


@never_cache
def automation_edit(request, pk=None):
    _guard(request)
    wf = get_object_or_404(Workflow, pk=pk) if pk else Workflow(trigger="lead_new", action="task", days=7)
    if request.method == "POST":
        P = request.POST

        def num(k, default=0):
            try:
                return max(0, min(int(P.get(k) or default), 365))
            except ValueError:
                return default
        data = {"name": (P.get("name") or "").strip()[:120], "trigger": P.get("trigger", ""), "action": P.get("action", ""), "days": num("days", 7),
                "stage": StageDefinition.objects.filter(pk=P.get("stage") or 0).first(), "only_source": (P.get("only_source") or "").strip()[:100],
                "employee": Employee.objects.filter(pk=P.get("employee") or 0, active=True).first(), "text": (P.get("text") or "").strip()[:2000],
                "snippet": Snippet.objects.filter(pk=P.get("snippet") or 0, kind="email").first(), "follow_in_days": num("follow_in_days", 0), "deposit_percent": num("deposit_percent", 50)}
        for k, v in data.items():
            setattr(wf, k, v)
        try:
            workflows.validate(data)
        except ValueError as exc:
            return render(request, "core/automation_form.html", _form_ctx(request, wf, str(exc)))
        wf.save()
        messages.success(request, "Saved. It starts off: switch it on from the list when you are ready.")
        return HttpResponseRedirect(reverse("automations"))
    return render(request, "core/automation_form.html", _form_ctx(request, wf))


@require_POST
def automation_toggle(request, pk):
    _guard(request)
    wf = get_object_or_404(Workflow, pk=pk)
    wf.enabled = not wf.enabled
    if wf.enabled:
        wf.enabled_on = timezone.now()
    wf.save(update_fields=["enabled", "enabled_on", "updated_at"])
    messages.success(request, f"\"{wf.name}\" is now {'ON. It reacts only to things that happen from now on' if wf.enabled else 'off'}.")
    return HttpResponseRedirect(reverse("automations"))


@require_POST
def automation_delete(request, pk):
    _guard(request)
    wf = get_object_or_404(Workflow, pk=pk)
    wf.delete()
    messages.success(request, "Deleted.")
    return HttpResponseRedirect(reverse("automations"))
