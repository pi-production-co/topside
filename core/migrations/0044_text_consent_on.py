from django.db import migrations


def turn_on(apps, schema_editor):
    """Existing installs start with 'Only text customers who agreed' ON: customers imported before this release never said yes to texts."""
    apps.get_model("core", "BrandSettings").objects.update(texts_need_consent=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0043_text_consent")]
    operations = [migrations.RunPython(turn_on, migrations.RunPython.noop)]
