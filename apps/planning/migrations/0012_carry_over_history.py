from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("planning", "0011_alter_studyplanitem_item_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="studyplanitem",
            name="carried_from",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="planchangelog",
            name="reason",
            field=models.CharField(
                choices=[
                    ("inactivity", "Inactivity"),
                    ("poor_mock", "Poor Mock"),
                    ("frequent_mistakes", "Frequent Mistakes"),
                    ("decay", "Decay"),
                    ("manual", "Manual"),
                    ("carry_over", "Carry Over"),
                ],
                max_length=32,
            ),
        ),
    ]
