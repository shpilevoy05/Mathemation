from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("content", "0012_theoryquestion"),
    ]

    operations = [
        migrations.AddField(
            model_name="assignment",
            name="source_ref",
            field=models.CharField(blank=True, db_index=True, default="", max_length=64),
        ),
        migrations.AddConstraint(
            model_name="assignment",
            constraint=models.UniqueConstraint(
                condition=~models.Q(source_ref=""),
                fields=("source_ref",),
                name="uniq_assignment_nonempty_source_ref",
            ),
        ),
    ]
