from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("practice", "0008_merge_backlog_and_repair_reviews"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="mistakebacklogitem",
            constraint=models.UniqueConstraint(
                condition=models.Q(status__in=["open", "in_review"]),
                fields=("student", "assignment"),
                name="uniq_open_backlog_student_assignment",
            ),
        ),
    ]
