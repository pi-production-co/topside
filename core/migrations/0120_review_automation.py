from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0119_instagram")]

    operations = [
        migrations.AlterField(model_name="workflow", name="trigger", field=models.CharField(choices=[('lead_new', 'A new lead arrives'), ('lead_quiet', 'A lead has gone quiet for some days'), ('lead_reply', 'A lead texts or emails back'), ('estimate_waiting', 'An estimate has had no answer for some days'), ('invoice_overdue', 'An invoice is past due by some days'), ('job_stage', 'A job moves into a stage'), ('job_done', 'A job was finished some days ago')], max_length=20)),
        migrations.AlterField(model_name="workflow", name="action", field=models.CharField(choices=[('task', 'Add a task'), ('notify', 'Tell someone by text and email'), ('text', 'Text the customer or lead'), ('email', 'Email the lead a saved email'), ('follow_up', 'Put the lead in the call queue'), ('assign', 'Assign the lead to someone'), ('review', 'Ask the customer for a review')], max_length=10)),
    ]
