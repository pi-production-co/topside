"""App setup: connects sign-in lockout, the change history, role groups and the signals that keep logins, visits, notes, stages and the ledger in step.
"""
from django.apps import AppConfig
from django.db.models.signals import m2m_changed, post_migrate, post_save, pre_save


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Records"            # shown in page headings ("Records > Jobs") instead of "Core"

    def ready(self):
        from django.contrib import admin
        from .signin import LockoutLoginForm
        admin.site.login_form = LockoutLoginForm                  # refuses a locked sign-in (core/lockout.py)
        from django.contrib.auth.signals import user_logged_in, user_login_failed
        user_login_failed.connect(_sign_in_failed, dispatch_uid="core_sign_in_failed")
        user_logged_in.connect(_sign_in_ok, dispatch_uid="core_sign_in_ok")
        from django.contrib.auth import get_user_model
        from . import people_photos
        get_user_model().avatar_url = property(people_photos.avatar_url)       # the top corner (Unfold) draws this login's employee picture
        from . import changelog
        changelog.connect()                                       # change history (core/changelog.py)
        admin.site.login_template = "core/login.html"           # adds the sign-in note (core/templates/core/login.html)
        post_migrate.connect(_make_role_groups, sender=self, dispatch_uid="core_make_role_groups")
        from .models import Employee
        pre_save.connect(_remember_login, sender=Employee, dispatch_uid="core_employee_pre")
        post_save.connect(_sync_login, sender=Employee, dispatch_uid="core_employee_post")
        from .models import Job as _Job
        from . import intake_carry
        post_save.connect(intake_carry.job_created, sender=_Job, dispatch_uid="core_intake_carry")
        from .models import MaterialOrder
        pre_save.connect(_remember_order_status, sender=MaterialOrder, dispatch_uid="core_order_status_pre")
        post_save.connect(_order_placed, sender=MaterialOrder, dispatch_uid="core_order_status_post")
        from .models import ScheduleEntry
        post_save.connect(_mark_new_visit, sender=ScheduleEntry, dispatch_uid="core_visit_new")
        from django.db.models.signals import post_delete
        from .models import Note
        post_save.connect(_note_changed, sender=Note, dispatch_uid="core_note_saved")
        post_delete.connect(_note_changed, sender=Note, dispatch_uid="core_note_deleted")
        from django.db.models.signals import pre_delete
        from .models import JobStageHistory
        post_save.connect(_stage_entered, sender=JobStageHistory, dispatch_uid="core_stage_entered")
        pre_delete.connect(_stage_undone, sender=JobStageHistory, dispatch_uid="core_stage_undone")
        from .models import CreditMemo, Invoice, InvoiceLine, Payment
        post_save.connect(_ledger_invoice, sender=Invoice, dispatch_uid="core_ledger_invoice")
        post_delete.connect(_ledger_invoice_gone, sender=Invoice, dispatch_uid="core_ledger_invoice_gone")
        post_save.connect(_ledger_line, sender=InvoiceLine, dispatch_uid="core_ledger_line")
        post_delete.connect(_ledger_line, sender=InvoiceLine, dispatch_uid="core_ledger_line_gone")
        post_save.connect(_ledger_payment, sender=Payment, dispatch_uid="core_ledger_payment")
        post_delete.connect(_ledger_payment_gone, sender=Payment, dispatch_uid="core_ledger_payment_gone")
        post_save.connect(_ledger_credit, sender=CreditMemo, dispatch_uid="core_ledger_credit")
        m2m_changed.connect(_match_new_visit, sender=ScheduleEntry.employees.through, dispatch_uid="core_visit_match")


def _make_role_groups(sender, **kwargs):
    """After migrate: make sure permissions exist, then create any missing role groups."""
    from django.apps import apps
    from django.contrib.auth.management import create_permissions

    using = kwargs.get("using", "default")
    for label in ("auth", "core"):
        create_permissions(apps.get_app_config(label), verbosity=0, using=using)
    from . import roles
    roles.ensure_groups()


def _remember_login(sender, instance, **kwargs):
    """Note which login the employee had before this save, so a change can be cleaned up."""
    instance._old_user_id = None
    if kwargs.get("raw"):
        return                                       # loading a backup: it already carries the right groups
    if instance.pk:
        instance._old_user_id = (
            sender.objects.filter(pk=instance.pk).values_list("user_id", flat=True).first()
        )


def _sync_login(sender, instance, **kwargs):
    from django.contrib.auth import get_user_model
    from . import roles

    if kwargs.get("raw"):
        return
    old_id = getattr(instance, "_old_user_id", None)
    if old_id and old_id != instance.user_id:
        old = get_user_model().objects.filter(pk=old_id).first()
        if old:
            roles.unlink_user(old)
    if instance.user_id:
        roles.sync_user(instance.user, instance.role, active=instance.active, extra_roles=instance.extra_role_list)


def _remember_order_status(sender, instance, **kwargs):
    """Note the status a Material order had before this save, so a move to Placed can be noticed (core/qbd_orders.py)."""
    instance._old_status = None
    if not kwargs.get("raw") and instance.pk:
        instance._old_status = type(instance).objects.filter(pk=instance.pk).values_list("status", flat=True).first()


def _order_placed(sender, instance, created, **kwargs):
    """An order that has just become Placed (or was made already placed): queue it for QuickBooks if automatic sending is on. Waits until the whole save is done,
    so lines saved a moment later (the admin saves them after the order) are included."""
    if kwargs.get("raw"):
        return
    from django.db import transaction

    from . import qbd_orders
    old = getattr(instance, "_old_status", None)
    if instance.status in qbd_orders.SENDABLE and old not in qbd_orders.SENDABLE:
        pk = instance.pk
        transaction.on_commit(lambda: qbd_orders.auto_queue(pk))


def _mark_new_visit(sender, instance, created, **kwargs):
    if created and not kwargs.get("raw"):
        instance._just_added = True


def _match_new_visit(sender, instance, action, reverse, **kwargs):
    """A visit that has just been added and names people who make up a crew is shown under that crew (core/crew_match.py)."""
    if action != "post_add" or reverse or not getattr(instance, "_just_added", False) or instance.assigned_crew_id:
        return
    from . import crew_match
    if crew_match.auto_match(instance.pk):
        instance.refresh_from_db(fields=["assigned_crew"])      # keep the object in step with what was saved


def _sign_in_failed(sender, credentials, request=None, **kwargs):
    from . import lockout
    lockout.record_failure(credentials.get("username"), lockout.client_ip(request))


def _sign_in_ok(sender, request, user, **kwargs):
    from . import lockout
    lockout.clear(user.get_username())


def _note_changed(sender, instance, **kwargs):
    """A job note was saved or deleted: update the job's Notes box in QuickBooks when that is turned on (core/qbo_notes.py)."""
    if kwargs.get("raw"):
        return
    from . import qbo_notes
    qbo_notes.auto(instance.job_id)


def _stage_entered(sender, instance, created, **kwargs):
    """A job entered a stage: add the tasks of any task template for that stage (core/tasks.py)."""
    if kwargs.get("raw") or not created:
        return
    from . import tasks
    tasks.create_from_templates(instance.job, instance.to_stage, history=instance)
    from django.db import transaction
    from . import stage_messages
    transaction.on_commit(lambda: stage_messages.on_stage_change(instance.pk))        # tell the customer, if this stage has a message turned on


def _stage_undone(sender, instance, **kwargs):
    """A stage move was undone (its history row deleted): remove the tasks it added that nobody has finished."""
    from . import tasks
    tasks.undo_for_history(instance)


# ---- the ledger follows invoices, payments and credits (core/posting.py) ----------------------------------------
def _ledger_invoice(sender, instance, **kwargs):
    if not kwargs.get("raw"):
        from . import posting
        posting.sync_invoice(instance)


def _ledger_invoice_gone(sender, instance, **kwargs):
    from . import posting
    from django.utils import timezone
    posting.sync_invoice_gone(instance.pk, instance.job, timezone.localdate(instance.sent_at or instance.created_at))


def _ledger_line(sender, instance, **kwargs):
    if kwargs.get("raw"):
        return
    from . import posting
    from .models import Invoice
    inv = Invoice.objects.filter(pk=instance.invoice_id).select_related("job").first()      # gone when the whole invoice is being deleted
    if inv is not None:
        posting.sync_invoice(inv)


def _ledger_payment(sender, instance, **kwargs):
    if not kwargs.get("raw"):
        from . import posting
        posting.sync_payment(instance)


def _ledger_payment_gone(sender, instance, **kwargs):
    from . import posting
    posting.sync_payment(instance, deleted=True)


def _ledger_credit(sender, instance, **kwargs):
    if not kwargs.get("raw"):
        from . import posting
        posting.sync_credit(instance)
