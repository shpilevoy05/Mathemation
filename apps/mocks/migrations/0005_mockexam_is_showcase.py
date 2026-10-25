from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("mocks", "0004_mockexam_kind"),
    ]

    operations = [
        migrations.AddField(
            model_name="mockexam",
            name="is_showcase",
            field=models.BooleanField(default=False),
        ),
    ]
