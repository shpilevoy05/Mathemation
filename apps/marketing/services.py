"""Атрибуция регистраций к посадочным страницам и рекламным кампаниям.

Сценарий: реклама в Директе ведёт на свою посадочную (главная или вариант
A/B/C) с UTM-метками. Посадочная кладёт в подписанную cookie, откуда пришёл
человек; при открытой регистрации это записывается в SignupAttribution.
"""

from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from urllib.parse import urlsplit

from django.conf import settings
from django.core import signing
from django.utils import timezone

from .models import Landing, SignupAttribution

COOKIE_NAME = "mm_src"
COOKIE_SALT = "marketing.attribution"
COOKIE_MAX_AGE = 90 * 24 * 60 * 60  # окно атрибуции — 90 дней
UTM_FIELDS = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term")
SESSION_GOAL_KEY = "metrika_goal"
SIGNUP_GOAL = "signup"

_LIMITS = {
    "utm_source": 100,
    "utm_medium": 100,
    "utm_campaign": 200,
    "utm_content": 200,
    "utm_term": 200,
    "yclid": 64,
    "referrer_host": 200,
}


def _clean(key: str, value) -> str:
    return str(value or "").strip()[: _LIMITS.get(key, 200)]


def _read_touch(request) -> dict | None:
    """Прочитать источник из cookie; подделанная или просроченная — как нет."""
    raw = request.COOKIES.get(COOKIE_NAME)
    if not raw:
        return None
    try:
        payload = signing.loads(raw, salt=COOKIE_SALT, max_age=COOKIE_MAX_AGE)
    except signing.BadSignature:
        return None
    return payload if isinstance(payload, dict) else None


def _has_campaign_marks(request) -> bool:
    return any(request.GET.get(key) for key in (*UTM_FIELDS, "yclid"))


def _referrer_host(request) -> str:
    host = urlsplit(request.META.get("HTTP_REFERER", "")).hostname or ""
    own = {h.lstrip(".") for h in settings.ALLOWED_HOSTS if h not in ("*", "")}
    return "" if host in own else host


def capture_landing_touch(request, response, landing: str) -> None:
    """Запомнить заход на посадочную в cookie ответа.

    Заход с метками кампании (UTM или yclid) перезаписывает прежний: в зачёт
    идёт последняя кампания. Заход без меток сохраняет уже записанный источник,
    чтобы возвращение на сайт напрямую не стирало кампанию, которая привела
    человека впервые.
    """
    if landing not in Landing.values:
        raise ValueError(f"Неизвестная посадочная: {landing!r}")
    if _read_touch(request) is not None and not _has_campaign_marks(request):
        return
    payload = {key: _clean(key, request.GET.get(key)) for key in UTM_FIELDS}
    payload.update(
        landing=landing,
        yclid=_clean("yclid", request.GET.get("yclid")),
        referrer_host=_clean("referrer_host", _referrer_host(request)),
        seen=int(timezone.now().timestamp()),
    )
    response.set_cookie(
        COOKIE_NAME,
        signing.dumps(payload, salt=COOKIE_SALT, compress=True),
        max_age=COOKIE_MAX_AGE,
        secure=not settings.DEBUG,
        httponly=True,
        samesite="Lax",
    )


def record_signup(user, request) -> SignupAttribution:
    """Записать источник регистрации и попросить Метрику засчитать цель."""
    touch = _read_touch(request) or {}
    landing = touch.get("landing", "")
    seen = touch.get("seen")
    attribution, _ = SignupAttribution.objects.get_or_create(
        user=user,
        defaults={
            "landing": landing if landing in Landing.values else "",
            **{key: _clean(key, touch.get(key)) for key in (*UTM_FIELDS, "yclid", "referrer_host")},
            "first_seen_at": (
                datetime.fromtimestamp(seen, tz=dt_timezone.utc) if isinstance(seen, int) else None
            ),
        },
    )
    request.session[SESSION_GOAL_KEY] = SIGNUP_GOAL
    return attribution
