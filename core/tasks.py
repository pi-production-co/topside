"""
Tasks: things someone has to do, by a date, usually for a job.

  * Anyone with an employee record sees the tasks assigned to them ("My tasks") and can mark those done, crew included.
  * People who may see tasks (owner, office, sales, project manager, dispatcher by default) can see everyone's.
  * Task templates add a set of tasks to a job when it enters a stage ("Contracted: order materials, pull the permit").
    Moving a job into the same stage twice never adds the same task twice, and undoing a stage move removes the tasks that move
    added, as long as nobody has finished them.

Pure data layer (no HTML) so it can be unit-tested; the pages are in core/task_views.py.
"""
from datetime import timedelta

from django.utils import timezone

from . import myday
from .models import Employee, Task, TaskTemplate

SOON_DAYS = 7           # "coming up" means due within this many days
RECENT_DONE_DAYS = 7    # finished tasks stay listed this long


def may_see_all(user):
    return user.has_perm("core.view_task") or user.has_perm("core.change_task")


def may_add(user):
    return user.has_perm("core.add_task")


def sees_my_tasks(request):
    """Sidebar rule: anyone with an employee record, or anyone who may see tasks."""
    u = request.user
    return myday.employee_for(u) is not None or may_see_all(u)


def may_finish(user, task):
    """Finish or reopen a task: the person it is assigned to, or anyone who may change tasks."""
    if user.has_perm("core.change_task"):
        return True
    emp = myday.employee_for(user)
    return bool(emp and task.assigned_to_id == emp.pk)


def add_months(d, n):
    """The same day n months later; a day that does not exist there (Jan 31 + 1 month) becomes the month's last day."""
    import calendar
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    m += 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def next_due(due, repeat, today=None):
    """The next due date for a repeating task: the one after `due` on its schedule, skipping any that are already past (a task finished
    three weeks late does not leave three overdue copies behind). Returns None when it does not repeat."""
    today = today or timezone.localdate()
    steps = {"weekly": lambda d, n: d + timedelta(days=7 * n), "biweekly": lambda d, n: d + timedelta(days=14 * n),
             "monthly": lambda d, n: add_months(d, n), "quarterly": lambda d, n: add_months(d, 3 * n), "yearly": lambda d, n: add_months(d, 12 * n)}
    if repeat not in steps:
        return None
    base = due or today
    n = 1
    while steps[repeat](base, n) <= today and n < 1000:
        n += 1
    return steps[repeat](base, n)


def add_next_occurrence(task, today=None):
    """A repeating task was finished: add the next one (once; finishing, reopening and finishing again does not add another)."""
    if not task.repeat or Task.objects.filter(repeated_from=task).exists():
        return None
    return Task.objects.create(title=task.title, notes=task.notes, job=task.job, assigned_to=task.assigned_to, repeat=task.repeat,
                               due_on=next_due(task.due_on, task.repeat, today), created_by=task.created_by, repeated_from=task)


def set_done(task, user, done=True):
    if done:
        if task.done_at is None:
            task.done_at, task.done_by = timezone.now(), user
            task.save(update_fields=["done_at", "done_by", "updated_at"])
            add_next_occurrence(task)
    elif task.done_at is not None:
        task.done_at, task.done_by = None, None
        task.save(update_fields=["done_at", "done_by", "updated_at"])
    return task


def _sort_key(t):
    return (t.due_on is None, t.due_on or timezone.localdate(), t.pk)


def buckets(tasks, today=None):
    """Sort tasks into {'overdue','today','soon','later','nodate','done'}, each in due-date order. `tasks` is any iterable of Task."""
    today = today or timezone.localdate()
    soon_end = today + timedelta(days=SOON_DAYS)
    out = {k: [] for k in ("overdue", "today", "soon", "later", "nodate", "done")}
    for t in tasks:
        if t.done_at is not None:
            out["done"].append(t)
        elif t.due_on is None:
            out["nodate"].append(t)
        elif t.due_on < today:
            out["overdue"].append(t)
        elif t.due_on == today:
            out["today"].append(t)
        elif t.due_on <= soon_end:
            out["soon"].append(t)
        else:
            out["later"].append(t)
    for k in out:
        out[k].sort(key=_sort_key if k != "done" else (lambda t: (-(t.done_at.timestamp()), t.pk)))
    return out


def open_and_recent(qs, today=None):
    """Open tasks plus the ones finished in the last few days."""
    cutoff = timezone.now() - timedelta(days=RECENT_DONE_DAYS)
    from django.db.models import Q
    return qs.filter(Q(done_at__isnull=True) | Q(done_at__gte=cutoff)).select_related("job__primary_contact", "assigned_to", "job__site")


def for_employee(emp):
    from django.db.models import Q
    return Task.objects.filter(assigned_to=emp) if emp else Task.objects.none()


def counts_for(emp, today=None):
    """{'overdue': n, 'today': n} of this person's open tasks."""
    today = today or timezone.localdate()
    qs = for_employee(emp).filter(done_at__isnull=True)
    return {"overdue": qs.filter(due_on__lt=today).count(), "today": qs.filter(due_on=today).count()}


def overall_counts(today=None):
    today = today or timezone.localdate()
    qs = Task.objects.filter(done_at__isnull=True)
    return {"overdue": qs.filter(due_on__lt=today).count(), "today": qs.filter(due_on=today).count(), "unassigned": qs.filter(assigned_to__isnull=True).count()}


def workload(today=None):
    """One row per person (and 'Nobody') with open, overdue and due-today counts. Busiest first."""
    today = today or timezone.localdate()
    rows = {}
    for t in Task.objects.filter(done_at__isnull=True).select_related("assigned_to"):
        key = t.assigned_to_id or 0
        r = rows.setdefault(key, {"emp": t.assigned_to, "name": t.assigned_to.name if t.assigned_to else "Nobody yet", "open": 0, "overdue": 0, "today": 0})
        r["open"] += 1
        if t.due_on and t.due_on < today:
            r["overdue"] += 1
        elif t.due_on == today:
            r["today"] += 1
    return sorted(rows.values(), key=lambda r: (-r["overdue"], -r["open"], r["name"]))


# --------------------------------------------------------------------------
# Templates
# --------------------------------------------------------------------------
def _assignee(item, job):
    if item.employee_id:
        return item.employee if item.employee.active else None
    if item.assign_to == "sales_rep":
        return job.sales_rep
    if item.assign_to == "project_manager":
        return job.project_manager
    return None


def create_from_templates(job, stage, history=None, today=None, user=None):
    """Add the tasks of every active template for `stage` to `job`. Returns the tasks created. A template item already used on this job is skipped."""
    today = today or timezone.localdate()
    made = []
    for tpl in TaskTemplate.objects.filter(stage=stage, active=True).prefetch_related("items"):
        for item in tpl.items.all():
            if Task.objects.filter(job=job, from_item=item).exists():
                continue
            made.append(Task.objects.create(
                title=item.title, job=job, assigned_to=_assignee(item, job), due_on=today + timedelta(days=item.days_after),
                from_item=item, stage_history=history, created_by=user or getattr(history, "changed_by", None)))
    return made


def undo_for_history(history):
    """A stage move was undone: remove the tasks it added that nobody has finished."""
    return Task.objects.filter(stage_history=history, done_at__isnull=True).delete()


def employee_choices():
    return Employee.objects.filter(active=True).order_by("name")
