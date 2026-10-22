"""Task pages: My tasks (and everyone's, for people who may see them), add, finish, delete (rules in core/tasks.py)."""
from datetime import date

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import myday, task_reminders, tasks
from .models import Employee, Job, Task


def _back(request, default):
    nxt = request.POST.get("next") or ""
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else default


def _scope(request, emp, all_ok):
    """Which tasks the page shows: 'me', 'all', 'none' (nobody yet) or an employee id. People who may not see everyone's tasks only get 'me'."""
    who = (request.GET.get("who") or "").strip()
    if not all_ok:
        return "me"
    if who in ("me", "all", "none") or who.isdigit():
        return "me" if (who == "me" and not emp) else who
    return "me" if emp else "all"


@never_cache
def tasks_page(request):
    u = request.user
    emp = myday.employee_for(u)
    all_ok = tasks.may_see_all(u)
    if not emp and not all_ok:
        raise PermissionDenied
    who = _scope(request, emp, all_ok)
    qs = Task.objects.all()
    shown = None
    if who == "me":
        qs, shown = qs.filter(assigned_to=emp), emp
    elif who == "none":
        qs = qs.filter(assigned_to__isnull=True)
    elif who.isdigit():
        shown = Employee.objects.filter(pk=int(who)).first()
        qs = qs.filter(assigned_to=shown) if shown else qs.none()
    today = timezone.localdate()
    b = tasks.buckets(tasks.open_and_recent(qs), today)
    sections = [("overdue", "Overdue"), ("today", "Due today"), ("soon", f"Coming up (next {tasks.SOON_DAYS} days)"), ("later", "Later"),
                ("nodate", "No due date"), ("done", f"Finished in the last {tasks.RECENT_DONE_DAYS} days")]
    can_add = tasks.may_add(u)
    ctx = {**admin.site.each_context(request), "title": "My tasks" if who == "me" else "Tasks", "emp": emp, "who": who, "shown": shown,
           "sections": [(k, label, b[k]) for k, label in sections if b[k]], "total_open": sum(len(b[k]) for k in b if k != "done"),
           "overdue_n": len(b["overdue"]), "today_n": len(b["today"]), "all_ok": all_ok, "can_add": can_add,
           "employees": tasks.employee_choices() if (all_ok or can_add) else [], "workload": tasks.workload(today) if (all_ok and who == "all") else [],
           "can_delete": u.has_perm("core.delete_task"), "can_change": u.has_perm("core.change_task"), "today": today, "repeat_choices": Task.Repeat.choices,
           "finish_ids": {t.pk for k in b for t in b[k] if tasks.may_finish(u, t)}, "next": request.get_full_path(),
           "waiting": tasks.blocked_ids([t.pk for k in b for t in b[k] if k != "done"])}
    return render(request, "core/tasks.html", ctx)


def _date(value):
    try:
        return date.fromisoformat((value or "").strip()) if (value or "").strip() else None
    except ValueError:
        return False


@require_POST
def task_add(request):
    u = request.user
    if not tasks.may_add(u):
        raise PermissionDenied
    back = _back(request, reverse("tasks"))
    title = " ".join((request.POST.get("title") or "").split())[:200]
    if not title:
        messages.error(request, "Type what needs doing first.")
        return HttpResponseRedirect(back)
    due = _date(request.POST.get("due"))
    if due is False:
        messages.error(request, "That due date was not understood. Pick it from the calendar.")
        return HttpResponseRedirect(back)
    job = None
    jid, jnum = (request.POST.get("job") or "").strip(), (request.POST.get("job_number") or "").strip()
    if jid.isdigit():
        job = Job.objects.filter(pk=int(jid)).first()
    elif jnum:
        job = Job.objects.filter(job_number__iexact=jnum).first()
        if not job:
            messages.error(request, f'No job has the number "{jnum}". Leave it empty for a task that is not about one job.')
            return HttpResponseRedirect(back)
    who = (request.POST.get("assigned_to") or "").strip()
    assignee = Employee.objects.filter(pk=int(who), active=True).first() if who.isdigit() else None
    repeat = request.POST.get("repeat") if request.POST.get("repeat") in dict(Task.Repeat.choices) else ""
    Task.objects.create(title=title, notes=(request.POST.get("notes") or "").strip()[:2000], job=job, assigned_to=assignee, due_on=due, repeat=repeat, created_by=u)
    messages.success(request, f'Added "{title}"' + (f" for {assignee.name}." if assignee else "."))
    return HttpResponseRedirect(back)


@require_POST
def task_done(request, pk):
    task = get_object_or_404(Task, pk=pk)
    if not tasks.may_finish(request.user, task):
        raise PermissionDenied
    done = request.POST.get("done", "1") != "0"
    try:
        tasks.set_done(task, request.user, done=done)
    except tasks.TaskError as exc:
        messages.error(request, str(exc))
    else:
        if done:
            ready = tasks.newly_ready(task)
            if ready:
                messages.success(request, "Now ready to start: " + ", ".join(f'"{t.title}"' for t in ready[:4]) + ".")
    return HttpResponseRedirect(_back(request, reverse("tasks")))


@never_cache
def task_waits(request, pk):
    """Choose which other tasks on the same job this one has to wait for."""
    task = get_object_or_404(Task.objects.select_related("job__primary_contact"), pk=pk)
    if not request.user.has_perm("core.change_task"):
        raise PermissionDenied
    back = reverse("tasks")
    if request.method == "POST":
        try:
            tasks.set_blockers(task, request.POST.getlist("wait"))
        except tasks.TaskError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Saved. This task waits for " + (f"{task.blocked_by.count()} other task(s)." if task.blocked_by.exists() else "nothing now."))
            return HttpResponseRedirect(_back(request, back))
    cands = tasks.candidates(task)
    have = set(task.blocked_by.values_list("pk", flat=True))
    shown = {t.pk: t for t in cands}
    for t in task.blocked_by.filter(done_at__isnull=False):
        shown.setdefault(t.pk, t)
    ctx = {**admin.site.each_context(request), "title": "Waits for", "task": task, "cands": sorted(shown.values(), key=lambda t: t.pk), "have": have,
           "next": request.POST.get("next") or request.GET.get("next") or back}
    return render(request, "core/task_waits.html", ctx)


@require_POST
def task_delete(request, pk):
    if not request.user.has_perm("core.delete_task"):
        raise PermissionDenied
    task = get_object_or_404(Task, pk=pk)
    title = task.title
    task.delete()
    messages.success(request, f'Deleted "{title}".')
    return HttpResponseRedirect(_back(request, reverse("tasks")))


@require_POST
def task_send_me(request):
    """Send the signed-in person their own task list right now (a way to check that email and texts reach them)."""
    emp = myday.employee_for(request.user)
    if not emp:
        raise PermissionDenied
    res = task_reminders.send_digest(emp, manual=True)
    sent = [c for c in ("email", "text") if res[c] == "sent"]
    if res["email"] == "nothing due":
        messages.info(request, "Nothing is overdue or due today, so there was nothing to send.")
    elif sent:
        messages.success(request, "Sent your task list by " + " and ".join(sent) + ".")
    else:
        why = {"off": "turned off for you", "no address": "no email address on your employee record", "no number": "no phone number on your employee record",
               "not set up": "not set up on this site yet", "failed": "tried and failed", "stopped": "stopped (you replied STOP)"}
        bits = [f"{label} {why.get(res[c], res[c])}" for c, label in (("email", "email"), ("text", "text")) if res[c] != "off" or c == "email"]
        messages.warning(request, "Nothing was sent: " + "; ".join(bits) + ". Ask the office to check your employee record (Email, Email me my task list).")
    return HttpResponseRedirect(_back(request, reverse("tasks")))
