from django.db import migrations


def forward(apps, schema_editor):
    """The app moved from /admin/ to /app/, so the pages saved filters belong to moved with it."""
    F = apps.get_model("core", "SavedFilter")
    for f in F.objects.filter(path__startswith="/admin/"):
        new = "/app/" + f.path[len("/admin/"):]
        if F.objects.filter(user=f.user, path=new, name=f.name).exists():
            continue
        f.path = new
        f.save(update_fields=["path"])


class Migration(migrations.Migration):
    dependencies = [("core", "0040_operations_checklist_template")]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
