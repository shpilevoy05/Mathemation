"""Косметика ученика для каждого шаблона.

Тема, аватар и рамка меняют весь кабинет, поэтому они нужны в `base.html`, а не
в контексте отдельной страницы.
"""

from apps.billing.access import is_enforced, subscription_state
from apps.economy.services import cosmetic_codes


def cosmetics(request):
    student = getattr(request, "chrome_student", None) or getattr(
        getattr(request, "user", None), "student_profile", None
    )
    if student is None:
        return {"ui_theme": "", "ui_avatar": "", "ui_frame": ""}

    codes = cosmetic_codes(student)
    return {
        "ui_theme": codes["theme"],
        "ui_avatar": codes["avatar"],
        "ui_frame": codes["frame"],
    }


def access(request):
    """Состояние подписки в шапке кабинета.

    Пока гейт выключен, блока нет вовсе: показывать «доступ открыт» там, где он
    открыт всем и всегда, — шум.
    """
    student = getattr(request, "chrome_student", None) or getattr(
        getattr(request, "user", None), "student_profile", None
    )
    if getattr(request, "demo", None):
        return {"access_state": None}
    if student is None or not is_enforced():
        return {"access_state": None}
    return {"access_state": subscription_state(student)}


def navigation(request):
    """Разделы рельса и активный маршрут.

    Считается здесь, а не в шаблоне: активность пункта и раскрытие группы —
    это правила, а не разметка, и их проверяют тестами.
    """
    from .navigation import nav_groups

    match = getattr(request, "resolver_match", None)
    route = match.url_name if match else ""
    route = {
        "demo_dashboard": "dashboard",
        "demo_map": "knowledge_map",
        "demo_track": "track",
        "demo_forecast": "forecast",
        "demo_schedule": "schedule",
        "demo_practice": "practice_backlog",
        "demo_daily": "daily_challenge",
        "demo_diagnostics": "diagnostics",
        "demo_mocks": "mocks",
        "demo_mock_result": "mock_result",
        "demo_arena": "arena",
        "demo_leagues": "leagues",
        "demo_shop": "shop",
        "demo_parent": "parent_dashboard",
    }.get(route, route)
    demo = getattr(request, "demo", None)
    groups = nav_groups(
        getattr(request, "user", None),
        demo_role=demo.get("role") if demo else None,
        demo_routes=demo.get("routes") if demo else None,
    )
    student = getattr(request, "chrome_student", None) or getattr(
        getattr(request, "user", None), "student_profile", None
    )
    from apps.gamification.services import streak_status

    return {
        "chrome_student": student,
        # Серия на рельсе: «N дней», серая, пока сегодня не было занятий.
        "rail_streak": streak_status(student) if student is not None else None,
        "show_chrome": bool(
            demo or getattr(getattr(request, "user", None), "is_authenticated", False)
        ),
        "nav_groups": [
            {
                "title": group.title,
                "icon": group.icon,
                "is_open": group.is_open(route),
                "is_single": group.is_single,
                "items": [
                    {
                        "label": item.label,
                        "short_label": item.short_label or item.label,
                        "url": item.url,
                        "icon": item.icon,
                        "is_active": item.is_active(route),
                    }
                    for item in group.items
                ],
            }
            for group in groups
        ],
    }
