from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0010_seed_smm_group")]

    operations = [
        migrations.AddField(
            model_name="studentprofile",
            name="is_showcase",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddField(
            model_name="parentprofile",
            name="is_showcase",
            field=models.BooleanField(db_index=True, default=False),
        ),
    ]
