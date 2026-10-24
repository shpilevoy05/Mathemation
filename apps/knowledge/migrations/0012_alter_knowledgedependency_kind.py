from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("knowledge", "0011_rename_trigonometry_cluster"),
    ]

    operations = [
        migrations.AlterField(
            model_name="knowledgedependency",
            name="kind",
            field=models.CharField(
                choices=[
                    ("prerequisite", "Обязательная"),
                    ("soft_prerequisite", "Желательная"),
                    ("supports", "Поддерживающая"),
                    ("related", "Близкая тема"),
                ],
                default="prerequisite",
                max_length=24,
            ),
        ),
    ]
