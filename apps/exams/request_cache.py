"""Request-scoped cache for the active, fully prefetched exam profile."""
from collections.abc import Callable
from contextvars import ContextVar
from typing import TypeVar


_NO_REQUEST = object()
_EMPTY = object()
_active_profile: ContextVar[object] = ContextVar(
    "active_exam_profile", default=_NO_REQUEST
)
Profile = TypeVar("Profile")


def get_active_profile(loader: Callable[[], Profile | None]) -> Profile | None:
    cached = _active_profile.get()
    if cached is _NO_REQUEST:
        return loader()
    if cached is _EMPTY:
        cached = loader()
        _active_profile.set(cached)
    return cached  # type: ignore[return-value]


def clear_active_profile_cache(**_kwargs) -> None:
    if _active_profile.get() is not _NO_REQUEST:
        _active_profile.set(_EMPTY)


class ActiveExamProfileCacheMiddleware:
    """Share one active-profile lookup among services handling a request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _active_profile.set(_EMPTY)
        try:
            return self.get_response(request)
        finally:
            _active_profile.reset(token)
