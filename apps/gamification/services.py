"""XP, configurable streaks and weekly quests."""
import math
from datetime import date, timedelta

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

from apps.events.models import Event
from apps.events.services import log_event

from .models import GamificationProfile, WeeklyQuest


XP_CORRECT_ATTEMPT = 10
XP_INCORRECT_ATTEMPT = 2
XP_COMPLETED_REVIEW = 15
XP_FINISHED_PLAN_ITEM = 5
STREAK_BADGES = [7, 15, 30, 50, 100, 150]


def level_for_xp(xp: int) -> int:
    """Derive the level from XP; persisted level is a read-side cache."""
    return math.floor(math.sqrt(max(0, xp) / 100)) + 1


def streak_mode() -> str:
    mode = getattr(settings, "STREAK_MODE", "daily")
    if mode not in {"daily", "weekly"}:
        raise ImproperlyConfigured("STREAK_MODE must be 'daily' or 'weekly'.")
    return mode


def week_start_for(value: date | None = None) -> date:
    value = value or timezone.localdate()
    return value - timedelta(days=value.weekday())


def _period_anchor(activity_date: date) -> date:
    return activity_date if streak_mode() == "daily" else week_start_for(activity_date)


def _get_locked_profile(student) -> GamificationProfile:
    GamificationProfile.objects.get_or_create(student=student)
    return GamificationProfile.objects.select_for_update().get(student=student)


def streak_unit() -> str:
    return "дн." if streak_mode() == "daily" else "нед."


def _plural(count: int, one: str, few: str, many: str) -> str:
    tail = count % 100
    if 11 <= tail <= 14:
        return many
    return {1: one, 2: few, 3: few, 4: few}.get(count % 10, many)


def streak_status(student, today: date | None = None) -> dict:
    """Серия для рельса: число, подпись и занимался ли ученик в текущем периоде.

    «Серым» серия становится, пока в текущем дне (неделе) не было занятия: она
    ещё жива, но сегодня не продлена.
    """
    try:
        profile = student.gamification_profile
    except GamificationProfile.DoesNotExist:
        profile = None
    count = profile.streak_current if profile else 0
    today = today or timezone.localdate()
    active = bool(profile and profile.streak_period_anchor == _period_anchor(today))
    if streak_mode() == "daily":
        unit = _plural(count, "день", "дня", "дней")
    else:
        unit = _plural(count, "неделя", "недели", "недель")
    return {"count": count, "label": f"{count} {unit}", "active": active}


def streak_badges(profile) -> list[dict]:
    return [
        {
            "days": days,
            "code": f"streak-{days}",
            "earned": profile.streak_best >= days,
        }
        for days in STREAK_BADGES
    ]


def next_streak_badge(profile) -> dict | None:
    for days in STREAK_BADGES:
        if profile.streak_best < days:
            return {"days": days, "left": days - profile.streak_current}
    return None


def _grant_streak_flame(student) -> None:
    from apps.economy.models import InventoryItem

    if InventoryItem.objects.filter(
        student=student, item__slot="frame", item__code="flame"
    ).exists():
        return

    from apps.economy.catalog import ensure_cosmetic

    item = ensure_cosmetic("frame", "flame")
    if item is not None:
        InventoryItem.objects.get_or_create(student=student, item=item)


@transaction.atomic
def award_xp(student, amount: int, source: str, **event_payload) -> GamificationProfile:
    if amount < 0:
        raise ValueError("XP award cannot be negative.")
    # Ускоритель из магазина увеличивает награду, но не меняет саму работу:
    # событие пишется с итоговой суммой и исходной, чтобы аналитика видела обе.
    from apps.economy.services import boosted_xp

    base_amount, amount = amount, boosted_xp(student, amount)
    if amount != base_amount:
        event_payload.setdefault("base_amount", base_amount)
    profile = _get_locked_profile(student)
    profile.xp += amount
    profile.level = level_for_xp(profile.xp)
    profile.save(update_fields=["xp", "level"])
    log_event(
        Event.Type.XP_AWARDED,
        student=student,
        amount=amount,
        source=source,
        total_xp=profile.xp,
        level=profile.level,
        **event_payload,
    )
    # Монеты магазина идут за тем же событием: XP — прогресс и стрики,
    # монеты — покупки. Один коэффициент, чтобы курсы не разъезжались.
    from apps.economy.services import reward_for_xp

    reward_for_xp(student, source=source, amount_xp=amount, total_xp=profile.xp)
    # Тот же опыт идёт в зачёт лиги — если ученик в ней участвует. Отдельной
    # валюты у соревнования нет: иначе появится способ фармить лигу вместо учёбы.
    from .leagues import add_league_xp

    add_league_xp(student, base_amount)
    return profile


@transaction.atomic
def advance_streak(student, activity_date: date | None = None) -> GamificationProfile:
    activity_date = activity_date or timezone.localdate()
    period = _period_anchor(activity_date)
    profile = _get_locked_profile(student)
    previous = profile.streak_period_anchor
    previous_best = profile.streak_best

    if previous == period:
        return profile

    period_step = timedelta(days=1 if streak_mode() == "daily" else 7)
    frozen_periods = 0
    if previous is None:
        profile.streak_current = 1
        event_type = Event.Type.STREAK_ADVANCED
    elif period == previous + period_step:
        profile.streak_current += 1
        event_type = Event.Type.STREAK_ADVANCED
    else:
        # Пропуск: заморозка из магазина закрывает пропущенные периоды по
        # одной штуке за период. Серия продолжается, а не начинается заново —
        # ровно за это её и покупали.
        missed = max((period - previous) // period_step - 1, 0)
        if missed and profile.streak_freezes >= missed:
            frozen_periods = missed
            profile.streak_freezes -= missed
            profile.streak_frozen_periods += missed
            profile.streak_current += 1
            event_type = Event.Type.STREAK_ADVANCED
        else:
            profile.streak_current = 1
            event_type = Event.Type.STREAK_RESET

    profile.streak_best = max(profile.streak_best, profile.streak_current)
    profile.streak_period_anchor = period
    profile.save(
        update_fields=[
            "streak_current", "streak_best", "streak_period_anchor",
            "streak_freezes", "streak_frozen_periods",
        ]
    )
    log_event(
        event_type,
        student=student,
        mode=streak_mode(),
        period_anchor=period.isoformat(),
        streak_current=profile.streak_current,
        streak_best=profile.streak_best,
        frozen_periods=frozen_periods,
        freezes_left=profile.streak_freezes,
    )
    if profile.streak_best >= 7:
        _grant_streak_flame(student)
    for days in STREAK_BADGES:
        if previous_best < days <= profile.streak_best:
            log_event(
                Event.Type.STREAK_MILESTONE,
                student=student,
                mode=streak_mode(),
                days=days,
                streak_current=profile.streak_current,
                streak_best=profile.streak_best,
            )
    return profile


@transaction.atomic
def generate_weekly_quests(student, week_start: date | None = None) -> list[WeeklyQuest]:
    """Create realistic quests from the active plan; repeated calls are safe."""
    from apps.planning.models import StudyPlanItem
    from apps.planning.services import get_active_plan
    from apps.practice.models import ReviewSchedule

    week_start = week_start_for(week_start)
    plan = get_active_plan(student)
    if plan is None:
        return []
    week_end = week_start + timedelta(days=6)
    week_items = plan.items.filter(due_date__range=(week_start, week_end))
    practice_count = week_items.filter(
        item_type=StudyPlanItem.ItemType.PRACTICE
    ).count()
    plan_item_count = week_items.count()
    review_count = ReviewSchedule.objects.filter(
        backlog_item__student=student,
        due_date__range=(week_start, week_end),
        status=ReviewSchedule.Status.PENDING,
    ).count()

    definitions = [
        (
            WeeklyQuest.QuestType.SOLVE_TASKS,
            "Решить задачи недели",
            max(3, practice_count),
            30,
        ),
        (
            WeeklyQuest.QuestType.FINISH_PLAN_ITEMS,
            "Продвинуться по плану",
            max(3, plan_item_count),
            25,
        ),
    ]
    if review_count:
        definitions.append(
            (
                WeeklyQuest.QuestType.COMPLETE_REVIEWS,
                "Закрепить сложные места",
                max(3, review_count),
                25,
            )
        )

    for quest_type, title, target_count, reward_xp in definitions:
        WeeklyQuest.objects.get_or_create(
            student=student,
            week_start=week_start,
            quest_type=quest_type,
            defaults={
                "title": title,
                "target_count": target_count,
                "reward_xp": reward_xp,
            },
        )
    return list(WeeklyQuest.objects.filter(student=student, week_start=week_start))


@transaction.atomic
def _advance_quest(student, quest_type: str, activity_date: date | None = None) -> None:
    activity_date = activity_date or timezone.localdate()
    current_week = week_start_for(activity_date)
    generate_weekly_quests(student, current_week)
    quests = WeeklyQuest.objects.select_for_update().filter(
        student=student,
        week_start=current_week,
        quest_type=quest_type,
        completed=False,
    )
    for quest in quests:
        quest.progress_count = min(quest.target_count, quest.progress_count + 1)
        just_completed = quest.progress_count >= quest.target_count
        quest.completed = just_completed
        quest.save(update_fields=["progress_count", "completed"])
        if just_completed:
            award_xp(
                student,
                quest.reward_xp,
                source="weekly_quest",
                quest_id=quest.id,
                quest_type=quest.quest_type,
            )
            log_event(
                Event.Type.QUEST_COMPLETED,
                student=student,
                quest_id=quest.id,
                quest_type=quest.quest_type,
                reward_xp=quest.reward_xp,
                week_start=quest.week_start.isoformat(),
            )


@transaction.atomic
def record_attempt_activity(
    student, is_correct: bool | None, activity_date: date | None = None
) -> GamificationProfile:
    advance_streak(student, activity_date)
    if is_correct is not None:
        award_xp(
            student,
            XP_CORRECT_ATTEMPT if is_correct else XP_INCORRECT_ATTEMPT,
            source="attempt",
            is_correct=is_correct,
        )
    _advance_quest(student, WeeklyQuest.QuestType.SOLVE_TASKS, activity_date)
    return GamificationProfile.objects.get(student=student)


@transaction.atomic
def record_review_activity(student, activity_date: date | None = None) -> GamificationProfile:
    advance_streak(student, activity_date)
    award_xp(student, XP_COMPLETED_REVIEW, source="review")
    _advance_quest(student, WeeklyQuest.QuestType.COMPLETE_REVIEWS, activity_date)
    return GamificationProfile.objects.get(student=student)


@transaction.atomic
def record_plan_item_activity(student, activity_date: date | None = None) -> GamificationProfile:
    advance_streak(student, activity_date)
    award_xp(student, XP_FINISHED_PLAN_ITEM, source="plan_item")
    _advance_quest(student, WeeklyQuest.QuestType.FINISH_PLAN_ITEMS, activity_date)
    return GamificationProfile.objects.get(student=student)


def gamification_snapshot(student, on_date: date | None = None) -> dict:
    on_date = on_date or timezone.localdate()
    quests = generate_weekly_quests(student, week_start_for(on_date))
    profile, _ = GamificationProfile.objects.get_or_create(student=student)
    from apps.economy.services import active_boost

    boost = active_boost(student)
    return {
        "xp": profile.xp,
        "level": level_for_xp(profile.xp),
        "streak_current": profile.streak_current,
        "streak_best": profile.streak_best,
        "streak_mode": streak_mode(),
        "streak_freezes": profile.streak_freezes,
        "xp_boost_percent": boost.bonus_percent if boost else 0,
        "xp_boost_until": boost.ends_at if boost else None,
        "quests": [
            {
                "id": quest.id,
                "week_start": quest.week_start,
                "title": quest.title,
                "quest_type": quest.quest_type,
                "target_count": quest.target_count,
                "progress_count": quest.progress_count,
                "completed": quest.completed,
                "reward_xp": quest.reward_xp,
                "progress_percent": min(
                    100, round(quest.progress_count * 100 / quest.target_count)
                ),
            }
            for quest in quests
        ],
    }

