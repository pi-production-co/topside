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


class TaskError(Exception):
    """A change that is not allowed. The message is shown as-is."""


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


# ---- dependencies (r178) --------------------------------------------------------------
def open_blockers(task):
    """The unfinished tasks this one waits for."""
    return list(task.blocked_by.filter(done_at__isnull=True).order_by("id"))


def blocked_ids(task_ids):
    """{task id: [titles it waits for]} for the given tasks (only those with unfinished blockers)."""
    out = {}
    for t_id, title in Task.blocked_by.through.objects.filter(from_task_id__in=list(task_ids), to_task__done_at__isnull=True).values_list("from_task_id", "to_task__title"):
        out.setdefault(t_id, []).append(title)
    return out


def _reaches(start, target):
    """True when `target` can be reached by following 'waits for' links from `start`."""
    seen, stack = set(), [start]
    while stack:
        cur = stack.pop()
        if cur == target:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(Task.blocked_by.through.objects.filter(from_task_id=cur).values_list("to_task_id", flat=True))
    return False


def candidates(task):
    """Tasks this one could wait for: the other unfinished tasks on the same job that do not already wait (even indirectly) for this one."""
    if not task.job_id:
        return []
    return [t for t in Task.objects.filter(job_id=task.job_id, done_at__isnull=True).exclude(pk=task.pk).order_by("id") if not _reaches(t.pk, task.pk)]


def set_blockers(task, ids):
    """Replace what this task waits for. Only unfinished-or-already-linked tasks on the same job; no loops."""
    if not task.job_id:
        raise TaskError("Only a task that belongs to a job can wait for other tasks.")
    want = {int(i) for i in ids if str(i).isdigit()}
    tasks = {t.pk: t for t in Task.objects.filter(pk__in=want)}
    if set(tasks) != want:
        raise TaskError("One of those tasks no longer exists. Refresh the page.")
    for t in tasks.values():
        if t.job_id != task.job_id:
            raise TaskError(f"\"{t.title}\" is on a different job.")
        if t.pk == task.pk:
            raise TaskError("A task can't wait for itself.")
        if _reaches(t.pk, task.pk):
            raise TaskError(f"\"{t.title}\" already waits for this task, so it can't also be what this task waits for.")
    task.blocked_by.set(tasks.values())
    return task


def newly_ready(task):
    """Tasks that were waiting on this one and have nothing left to wait for (call after it is finished)."""
    return [t for t in task.blocking.filter(done_at__isnull=True) if not open_blockers(t)]


def set_done(task, user, done=True):
    if done:
        if task.done_at is None:
            waiting = open_blockers(task)
            if waiting:
                raise TaskError("Finish " + " and ".join(f"\"{t.title}\"" for t in waiting[:3]) + (" and more" if len(waiting) > 3 else "") + " first.")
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
        by_item = {t.from_item_id: t for t in made if t.from_item_id}
        for item in tpl.items.all():                                   # "only after" links, inside this template
            mine, before = by_item.get(item.pk), by_item.get(item.after_id) if item.after_id and item.after_id != item.pk else None
            if mine and before and before.job_id == mine.job_id and item.after.template_id == item.template_id:
                mine.blocked_by.add(before)
    return made


def undo_for_history(history):
    """A stage move was undone: remove the tasks it added that nobody has finished."""
    return Task.objects.filter(stage_history=history, done_at__isnull=True).delete()


def employee_choices():
    return Employee.objects.filter(active=True).order_by("name")
