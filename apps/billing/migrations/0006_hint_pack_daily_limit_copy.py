from django.db import migrations

OLD = "50 наводящих подсказок сверх месячного лимита. Готовых решений наставник не выдаёт."
NEW = "50 наводящих подсказок сверх дневного лимита тарифа. Готовых решений наставник не выдаёт."


def daily_limit_copy(apps, schema_editor):
    """Лимит подсказок стал дневным (3 / 10 / без ограничений). Текст из панели не трогаем."""
    AddOn = apps.get_model("billing", "AddOn")
    AddOn.objects.filter(code="extra-hints", description=OLD).update(description=NEW)


def monthly_limit_copy(apps, schema_editor):
    AddOn = apps.get_model("billing", "AddOn")
    AddOn.objects.filter(code="extra-hints", description=NEW).update(description=OLD)


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0005_retire_invoice_payment_method"),
    ]

    operations = [
        migrations.RunPython(daily_limit_copy, monthly_limit_copy),
    ]
