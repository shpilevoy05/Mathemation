from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("content", "0014_assignment_figure"),
        ("practice", "0006_alter_attempt_context"),
    ]

    operations = [
        migrations.AlterField(
            model_name="mistakebacklogitem",
            name="status",
            field=models.CharField(
                choices=[
                    ("open", "Open"),
                    ("in_review", "In Review"),
                    ("resolved", "Resolved"),
                    ("merged", "Merged"),
                ],
                default="open",
                max_length=16,
            ),
        ),
        migrations.AlterField(
            model_name="reviewschedule",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Pending"),
                    ("completed", "Completed"),
                    ("missed", "Missed"),
                    ("cancelled", "Cancelled"),
                ],
                default="pending",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="reviewschedule",
            name="assignment",
            field=models.ForeignKey(
                blank=True,
                help_text="Аналогичная задача; null означает исходную задачу карточки.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="scheduled_reviews",
                to="content.assignment",
            ),
        ),
    ]
