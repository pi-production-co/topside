"""
Change history: who changed what, and when, on jobs and the money records (invoices, payments, estimates, their lines, contracts).

Written automatically from saves and deletes made while someone is signed in (RememberWho middleware puts the request here), or
inside `actor("...")` for the customer's online acceptance. Saves with no one behind them (imports run in the background,
management commands, tests) are not logged. Only fields that really changed are kept, as readable text ("Draft -> Sent"),
so the log still reads right after a choice list or a name changes. Shown to owners and admins at Setup > Activity.
"""
import threading
from contextlib import contextmanager
from decimal import Decimal

from django.db.models.signals import post_delete, post_save, pre_save

_state = threading.local()

# model key -> (label, fields to leave out)
TRACKED = {
    "job": ("Job", {"id", "created_at", "updated_at"}),
    "invoice": ("Invoice", {"id", "created_at", "updated_at", "share_token", "first_viewed_at", "last_viewed_at", "view_count", "qbo_id", "qbo_sync_token", "qbo_hash", "qbo_synced_at", "qbo_error", "qbo_pay_url", "app_data"}),
    "invoiceline": ("Invoice line", {"id"}),
    "payment": ("Payment", {"id", "created_at", "updated_at"}),
    "estimate": ("Estimate", {"id", "created_at", "updated_at", "share_token", "first_viewed_at", "last_viewed_at", "view_count", "decided_ip"}),
    "estimateline": ("Estimate line", {"id"}),
    "expenseaccount": ("Expense account", {"id", "created_at", "updated_at"}),
    "contract": ("Contract", {"id", "created_at", "updated_at"}),
}


# ---- who ------------------------------------------------------------------------------------------------------
def set_request(request):
    _state.request = request


def clear():
    _state.request = None


@contextmanager
def actor(label):
    """Count everything saved inside as done by this named actor (no login)."""
    before = getattr(_state, "label", None)
    _state.label = label
    try:
        yield
    finally:
        _state.label = before


def who():
    """(user or None, name) of whoever is behind this save, or None when nobody is."""
    label = getattr(_state, "label", None)
    if label:
        return None, label
    request = getattr(_state, "request", None)
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        return user, user.get_username()
    return None


# ---- what -----------------------------------------------------------------------------------------------------
def _fields(instance, skip):
    return [f for f in instance._meta.concrete_fields if f.name not in skip]


def _raw(instance, field):
    return field.value_from_object(instance)


def _show(field, value):
    if value is None or value == "":
        return "(blank)"
    if field.choices:
        return str(dict(field.flatchoices).get(value, value))
    if field.is_relation:
        try:
            return str(field.related_model.objects.get(pk=value))
        except Exception:
            return f"#{value}"
    if field.name.endswith("_cents"):
        return f"${value / 100:,.2f}"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if hasattr(value, "isoformat"):
        return value.isoformat(sep=" ", timespec="minutes") if hasattr(value, "hour") else value.isoformat()
    text = str(value)
    return text if len(text) <= 300 else text[:297] + "..."


def _label(field):
    name = field.verbose_name
    if field.name.endswith("_cents"):
        name = str(name).replace(" cents", "").replace("cents", "").strip() or field.name
    return str(name)[:1].upper() + str(name)[1:]


def job_of(instance):
    from .models import Job
    try:
        if isinstance(instance, Job):
            return instance
        if hasattr(instance, "job_id") and instance.job_id:
            return instance.job
        if hasattr(instance, "invoice_id"):
            return instance.invoice.job
        if hasattr(instance, "estimate_id"):
            return instance.estimate.job
    except Exception:
        pass
    return None


_dying = set()          # ids of jobs being deleted right now: their records' log rows must not point at them


def _job_dying(sender, instance, **kwargs):
    _dying.add(instance.pk)


def _job_gone(sender, instance, **kwargs):
    _dying.discard(instance.pk)


def _write(instance, action, changes, key):
    from .models import ChangeLog, Job
    actor_ = who()
    if actor_ is None:
        return
    user, name = actor_
    job = job_of(instance)
    label = TRACKED[key][0]
    # A job's estimates, invoices and so on are deleted before the job row is. A log row pointing at that job would be left dangling
    # (the database refuses it when the delete commits), so those rows are written without the link; the job's own "deleted" entry keeps the story.
    linked = job if job is not None and job.pk not in _dying and Job.objects.filter(pk=job.pk).exists() else None
    ChangeLog.objects.create(user=user, who=name[:150], action=action, model=key, label=label, object_id=instance.pk, object_repr=str(instance)[:200],
                             job=linked, changes=changes)


# ---- signals --------------------------------------------------------------------------------------------------
def _key(sender):
    return sender._meta.model_name


def _before(sender, instance, raw=False, **kwargs):
    instance._cl_old = None
    if raw or who() is None or not instance.pk:
        return
    old = sender.objects.filter(pk=instance.pk).first()
    if old is not None:
        instance._cl_old = {f.name: _raw(old, f) for f in _fields(old, TRACKED[_key(sender)][1])}


def _after(sender, instance, created, raw=False, update_fields=None, **kwargs):
    if raw or who() is None:
        return
    key = _key(sender)
    skip = TRACKED[key][1]
    if created:
        changes = [{"f": _label(f), "o": "", "n": _show(f, _raw(instance, f))} for f in _fields(instance, skip) if _raw(instance, f) not in (None, "", False, 0)]
        _write(instance, "created", changes, key)
        return
    old = getattr(instance, "_cl_old", None)
    if old is None:
        return
    only = set(update_fields) if update_fields else None
    changes = []
    for f in _fields(instance, skip):
        if only is not None and f.name not in only and f.attname not in only:
            continue
        new = _raw(instance, f)
        if old.get(f.name) != new:
            changes.append({"f": _label(f), "o": _show(f, old.get(f.name)), "n": _show(f, new)})
    if changes:
        _write(instance, "changed", changes, key)


def _deleted(sender, instance, **kwargs):
    if who() is None:
        return
    key = _key(sender)
    changes = [{"f": _label(f), "o": _show(f, _raw(instance, f)), "n": ""} for f in _fields(instance, TRACKED[key][1]) if _raw(instance, f) not in (None, "", False, 0)]
    _write(instance, "deleted", changes, key)


def connect():
    from django.apps import apps
    from django.db.models.signals import pre_delete
    job_model = apps.get_model("core", "job")
    pre_delete.connect(_job_dying, sender=job_model, dispatch_uid="cl_job_dying")
    post_delete.connect(_job_gone, sender=job_model, dispatch_uid="cl_job_gone")
    for key in TRACKED:
        model = apps.get_model("core", key)
        pre_save.connect(_before, sender=model, dispatch_uid=f"cl_pre_{key}")
        post_save.connect(_after, sender=model, dispatch_uid=f"cl_post_{key}")
        post_delete.connect(_deleted, sender=model, dispatch_uid=f"cl_del_{key}")


def history_url(obj):
    from django.urls import reverse
    return reverse("admin:core_changelog_changelist") + f"?object={obj._meta.model_name}:{obj.pk}"


def summary(entry, limit=3):
    parts = []
    for c in (entry.changes or [])[:limit]:
        if entry.action == "changed":
            parts.append(f"{c['f']}: {c['o']} → {c['n']}")
        elif entry.action == "created":
            parts.append(f"{c['f']}: {c['n']}")
        else:
            parts.append(f"{c['f']}: {c['o']}")
    extra = len(entry.changes or []) - limit
    return "; ".join(parts) + (f"; and {extra} more" if extra > 0 else "")
