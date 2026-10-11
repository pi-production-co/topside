from django.db import migrations


def grant(apps, schema_editor):
    """Office may now delete what it works with (not money). Adds to the existing Office group once; does not touch other changes made by hand."""
    from django.contrib.auth.management import create_permissions
    from django.apps import apps as real_apps

    Group = apps.get_model("auth", "Group")
    group = Group.objects.filter(name="Role - Office").first()
    if not group:
        return                                  # fresh database: the group is created from the new defaults
    create_permissions(real_apps.get_app_config("core"), verbosity=0, using=schema_editor.connection.alias)
    from core import roles
    wanted = {("core", c) for (_, c) in roles.codenames("office") if c.startswith("delete_")}
    Permission = apps.get_model("auth", "Permission")
    perms = [p for p in Permission.objects.filter(content_type__app_label="core").select_related("content_type") if ("core", p.codename) in wanted]
    group.permissions.add(*perms)


class Migration(migrations.Migration):
    dependencies = [("core", "0018_next_job_number"), ("auth", "0012_alter_user_first_name_max_length")]
    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
