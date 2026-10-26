from django.db import migrations, models


class Migration(migrations.Migration):
    """
    Repair. The Job fields added in 0085 (work type, customer type, callback) were removed again by 0086_remove_job_callback_cost_cents_and_more,
    which was generated while models.py was missing them. They are put back here. Also: one Ninety row takes one Topside number, and one
    number can feed several rows.
    """

    dependencies = [("core", "0087_merge_20261026_0829")]

    operations = [
        migrations.AddField(
            model_name="job",
            name="callback_cost_cents",
            field=models.BigIntegerField(
                default=0,
                help_text="What the callback cost us (labor, material, anything we did not bill).",
                verbose_name="Callback cost",
            ),
        ),
        migrations.AddField(
            model_name="job",
            name="customer_type",
            field=models.CharField(
                blank=True,
                choices=[("residential", "Residential"), ("commercial", "Commercial")],
                help_text="Who the work is for. Used for reports.",
                max_length=12,
                verbose_name="Customer type",
            ),
        ),
        migrations.AddField(
            model_name="job",
            name="is_callback",
            field=models.BooleanField(
                default=False,
                help_text="Tick when we had to come back to fix something on work we already did. Put what it cost us below.",
                verbose_name="Callback",
            ),
        ),
        migrations.AddField(
            model_name="job",
            name="work_type",
            field=models.CharField(
                blank=True,
                choices=[
                    ("reroof", "Re-roof"),
                    ("repair", "Repair"),
                    ("construction", "General construction"),
                    ("pmp", "PMP"),
                ],
                help_text="What the work is. Used for reports. Job type above still decides the stages.",
                max_length=14,
                verbose_name="Work type",
            ),
        ),
        migrations.AlterField(model_name="ninetylink", name="measure_key", field=models.CharField(max_length=40)),
        migrations.AlterField(model_name="ninetylink", name="kpi_id", field=models.CharField(max_length=40, unique=True, verbose_name="Ninety row id")),
    ]
