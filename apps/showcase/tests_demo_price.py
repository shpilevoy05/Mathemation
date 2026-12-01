from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.billing.models import Tariff

from .services import demo_payload


@override_settings(TRIAL_DAYS=7)
class DemoPriceTests(TestCase):
    def test_payload_uses_cheapest_active_monthly_plan_and_formats_thousands(self):
        Tariff.objects.create(
            code="annual",
            title="Годовой",
            price_rub=Decimal("100.00"),
            period_days=365,
        )
        Tariff.objects.create(
            code="standard",
            title="Стандарт",
            price_rub=Decimal("1990.00"),
            period_days=30,
        )
        Tariff.objects.create(
            code="base",
            title="Базовый",
            price_rub=Decimal("1490.00"),
            period_days=30,
        )

        self.assertEqual(
            demo_payload("student")["price"],
            {
                "amount": "1\u202f490 ₽",
                "period": "в месяц",
                "trial_days": 7,
                "pricing_url": reverse("pricing"),
            },
        )

    def test_payload_formats_price_without_a_thousands_separator(self):
        Tariff.objects.create(
            code="base",
            title="Базовый",
            price_rub=Decimal("990.00"),
            period_days=30,
        )

        self.assertEqual(demo_payload("parent")["price"]["amount"], "990 ₽")

    def test_payload_price_is_none_without_active_monthly_plans(self):
        Tariff.objects.create(
            code="inactive",
            title="Архивный",
            price_rub=Decimal("990.00"),
            period_days=30,
            is_active=False,
        )

        self.assertIsNone(demo_payload("student")["price"])
