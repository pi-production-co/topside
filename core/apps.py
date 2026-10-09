from django.apps import AppConfig
from django.db.models.signals import post_migrate, post_save, pre_save


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from django.contrib import admin
        admin.site.login_template = "core/login.html"           # adds the sign-in note (core/templates/core/login.html)
        post_migrate.connect(_make_role_groups, sender=self, dispatch_uid="core_make_role_groups")
        from .models import Employee
        pre_save.connect(_remember_login, sender=Employee, dispatch_uid="core_employee_pre")
        post_save.connect(_sync_login, sender=Employee, dispatch_uid="core_employee_post")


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
        roles.sync_user(instance.user, instance.role, active=instance.active)
