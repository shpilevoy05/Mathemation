"""Тестовый ученик для команды: всё открыто, чтобы проверять экраны без прохождения.

Не для настоящих учеников. Вызывается командой create_test_student.
"""

from __future__ import annotations

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.content.models import Lesson, LessonProgress
from apps.economy.models import LedgerEntry, ShopItem
from apps.economy.services import get_wallet, grant
from apps.economy.models import InventoryItem
from apps.gamification.leagues import enable_leagues, membership_for
from apps.gamification.models import LEAGUE_ORDER, GamificationProfile
from apps.knowledge.models import KnowledgeNode
from apps.knowledge.services import set_mastery

# Освоение выше порога (MASTERY_THRESHOLD = 70), но не 100 — чтобы прогноз и
# карта выглядели как у сильного ученика, а не как заглушка.
UNLOCKED_MASTERY = 95.0
TEST_SIGMAS = 100_000
TEST_XP = 12_000


@transaction.atomic
def unlock_everything(student) -> dict:
    """Открыть ученику все навыки, уроки, косметику и высшую лигу.

    Идемпотентно: повторный запуск освежает освоение (сдвигает дату практики)
    и доливает сигмы до TEST_SIGMAS, ничего не дублируя.
    """
    now = timezone.now()

    nodes = list(KnowledgeNode.objects.exclude(node_type=KnowledgeNode.NodeType.GROUP))
    for node in nodes:
        mastery = set_mastery(student, node, UNLOCKED_MASTERY)
        # Самый длинный срок удержания: иначе через две недели всё станет
        # «подзабылось» и вернётся в план.
        mastery.retention_days = settings.PLAN_REVIEW_MAX_RETENTION_DAYS
        mastery.save(update_fields=["retention_days"])

    lesson_node_ids = set(
        Lesson.objects.filter(node__isnull=False).values_list("node_id", flat=True)
    )
    for node_id in lesson_node_ids:
        LessonProgress.objects.update_or_create(
            student=student,
            node_id=node_id,
            defaults={"material_viewed_at": now, "summary_downloaded_at": now},
        )

    cosmetics = ShopItem.objects.filter(is_active=True).exclude(slot=ShopItem.Slot.BOOST)
    for item in cosmetics:
        InventoryItem.objects.get_or_create(student=student, item=item)

    wallet = get_wallet(student)
    if wallet.balance < TEST_SIGMAS:
        grant(
            student,
            TEST_SIGMAS - wallet.balance,
            LedgerEntry.Reason.ADMIN_GRANT,
            f"qa-unlock-{now:%Y%m%d%H%M%S%f}",
            comment="Тестовый ученик: всё открыто",
        )

    profile, _ = GamificationProfile.objects.get_or_create(student=student)
    profile.league = LEAGUE_ORDER[-1]
    profile.xp = max(profile.xp, TEST_XP)
    profile.save(update_fields=["league", "xp"])
    member = membership_for(student)
    if member is not None and member.cohort.league != profile.league:
        # Место в нижней когорте текущего сезона уступаем: лестница лиг
        # открывается по лиге когорты.
        member.delete()
    enable_leagues(student)

    return {
        "skills": len(nodes),
        "lessons": len(lesson_node_ids),
        "cosmetics": cosmetics.count(),
        "sigmas": get_wallet(student).balance,
        "league": profile.league,
    }
