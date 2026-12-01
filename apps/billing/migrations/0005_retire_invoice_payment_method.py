from django.db import migrations


def retire_invoice(apps, schema_editor):
    """Убрать «Счёт для организации» с витрины: как он будет работать, ещё не решено.

    Способ не удаляется, а выключается — его можно вернуть в панели.
    """
    PaymentMethod = apps.get_model("billing", "PaymentMethod")
    PaymentMethod.objects.filter(code="invoice").update(is_active=False)


def restore_invoice(apps, schema_editor):
    PaymentMethod = apps.get_model("billing", "PaymentMethod")
    PaymentMethod.objects.filter(code="invoice").update(is_active=True)


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0004_promotion_code_unique_when_active"),
    ]

    operations = [
        migrations.RunPython(retire_invoice, restore_invoice),
    ]
