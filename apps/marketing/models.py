from django.conf import settings
from django.db import models


class Landing(models.TextChoices):
    """Посадочные страницы, между которыми сравнивается конверсия."""

    MAIN = "main", "Главная (тетрадь)"
    A = "a", "Вариант A — ближе к Acctual"
    B = "b", "Вариант B — для родителя"
    C = "c", "Вариант C — разбор демоверсии"
    NONE = "", "Без посадочной (прямой заход на регистрацию)"


class SignupAttribution(models.Model):
    """Откуда пришёл зарегистрировавшийся: посадочная и метки рекламы.

    Пишется один раз при открытой регистрации из подписанной cookie, которую
    ставит посадочная страница. Это серверная правда о конверсии: в отличие от
    Метрики, её не режут блокировщики рекламы.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="signup_attribution",
        verbose_name="пользователь",
    )
    landing = models.CharField(
        "посадочная", max_length=8, choices=Landing.choices, blank=True, db_index=True
    )
    utm_source = models.CharField("utm_source", max_length=100, blank=True, db_index=True)
    utm_medium = models.CharField("utm_medium", max_length=100, blank=True)
    utm_campaign = models.CharField("utm_campaign", max_length=200, blank=True, db_index=True)
    utm_content = models.CharField("utm_content", max_length=200, blank=True)
    utm_term = models.CharField("utm_term", max_length=200, blank=True)
    yclid = models.CharField("yclid (клик Директа)", max_length=64, blank=True)
    referrer_host = models.CharField("сайт-источник", max_length=200, blank=True)
    first_seen_at = models.DateTimeField("первый заход на посадочную", null=True, blank=True)
    created_at = models.DateTimeField("регистрация", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "источник регистрации"
        verbose_name_plural = "источники регистраций"
        ordering = ["-created_at"]

    def __str__(self):
        landing = self.get_landing_display() if self.landing else "без посадочной"
        return f"{self.user} · {landing} · {self.utm_campaign or 'без кампании'}"
