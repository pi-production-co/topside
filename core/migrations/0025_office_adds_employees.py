from django.db import migrations


def grant(apps, schema_editor):
    """The existing Office group may now add and change employees (not delete them). Nothing else is touched."""
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    group = Group.objects.filter(name="Role - Office").first()
    if group:
        group.permissions.add(*Permission.objects.filter(content_type__app_label="core", codename__in=["add_employee", "change_employee"]))


class Migration(migrations.Migration):
    dependencies = [("core", "0024_loginflag")]
    operations = [migrations.RunPython(grant, migrations.RunPython.noop)]
