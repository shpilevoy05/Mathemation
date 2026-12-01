"""Canonical validation for public account usernames."""

import re
import unicodedata

from django.core.exceptions import ValidationError

from .models import User

USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
USERNAME_ERROR = (
    "Логин должен содержать от 3 до 32 латинских строчных букв, цифр "
    "или символов _ . -"
)


def normalize_username(value: str) -> str:
    raw = (value or "").strip()
    normalized = unicodedata.normalize("NFKC", raw)
    # Compatibility glyphs (for example full-width Latin letters) are too
    # visually deceptive for an identifier even though NFKC can fold them.
    if normalized != raw:
        raise ValidationError(USERNAME_ERROR)
    normalized = normalized.lower()
    if not USERNAME_RE.fullmatch(normalized):
        raise ValidationError(USERNAME_ERROR)
    return normalized


def canonical_login_username(value: str) -> str:
    """Canonical throttle/login key for newly normalized usernames."""
    return unicodedata.normalize("NFKC", (value or "").strip()).lower()


def validate_available_username(value: str) -> str:
    normalized = normalize_username(value)
    # This indexed comparison deliberately does not catch the rare legacy case
    # where two stored usernames differ only after NFKC folding.
    if User.objects.filter(username__iexact=normalized).exists():
        raise ValidationError("Пользователь с таким логином уже существует.")
    return normalized
