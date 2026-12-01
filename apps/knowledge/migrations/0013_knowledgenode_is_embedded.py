from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("knowledge", "0012_alter_knowledgedependency_kind"),
    ]

    operations = [
        migrations.AddField(
            model_name="knowledgenode",
            name="is_embedded",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Отслеживается в освоении, но не получает отдельного времени "
                    "и отдельных пунктов плана"
                ),
                verbose_name="Встроенный навык",
            ),
        ),
    ]
