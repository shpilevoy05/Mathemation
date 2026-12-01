from types import SimpleNamespace

from django.test import TestCase
from django.urls import reverse

from apps.billing.comparison import comparison_table


class ComparisonTableTests(TestCase):
    def test_cells_follow_tariff_order_and_unknown_tariff_gets_no(self):
        tariffs = [SimpleNamespace(code="expert"), SimpleNamespace(code="solo"), SimpleNamespace(code="new")]
        rows = {row["label"]: row["cells"] for section in comparison_table(tariffs) for row in section["rows"]}
        expert_review = rows["Проверка второй части экспертом"]
        self.assertEqual(expert_review[0]["kind"], "text")
        self.assertEqual(expert_review[1]["kind"], "no")
        self.assertEqual(expert_review[2]["kind"], "no")

    def test_pricing_page_shows_table_and_hides_invoice_and_version(self):
        from apps.billing.models import PaymentMethod, Tariff

        Tariff.objects.create(code="solo", title="Самостоятельно", price_rub=2900, period_days=30, version=1)
        PaymentMethod.objects.update_or_create(code="invoice", defaults={"title": "Счёт для организации", "is_active": False})
        html = self.client.get(reverse("pricing")).content.decode()
        self.assertIn("Что входит в тарифы", html)
        self.assertNotIn("Версия тарифа", html)
        self.assertNotIn("Счёт для организации", html)
        self.assertNotIn("настраиваются администратором", html)
