from django.conf import settings

from .services import SESSION_GOAL_KEY


def metrika(request):
    """Счётчик Метрики только для гостевых страниц.

    В кабинете ученика и родителя Метрика не грузится: там данные детей, и
    рекламной аналитике там делать нечего. Исключение — первая страница после
    регистрации: на ней один раз засчитывается цель «signup» для Директа.

    Общая HTML гостевых страниц кешируется для всех (shared_render_request),
    поэтому здесь нельзя ничего, что отличается от посетителя к посетителю,
    кроме цели после регистрации — та страница уже персональная.
    """
    counter = settings.METRIKA_COUNTER_ID
    if not counter.isdigit():
        return {}
    session = getattr(request, "session", None)
    goal = session.pop(SESSION_GOAL_KEY, "") if session is not None else ""
    user = getattr(request, "user", None)
    is_guest = user is None or not user.is_authenticated
    if not (is_guest or goal):
        return {}
    return {"metrika_counter_id": counter, "metrika_goal": goal}
