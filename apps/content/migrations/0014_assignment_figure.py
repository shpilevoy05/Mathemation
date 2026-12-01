from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("content", "0013_assignment_source_ref"),
    ]

    operations = [
        migrations.AddField(
            model_name="assignment",
            name="figure",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
