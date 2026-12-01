"""Idempotent loader for methodist-reviewable part-1 draft lessons."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count

from apps.knowledge.markup.ege2027 import SKILLS
from apps.knowledge.models import KnowledgeNode

from ..models import Lesson, TheoryBlock
from ..services import publish_lesson
from ..task12_lessons import LESSON_SPECS as TASK12_LESSON_SPECS
from ..visibility import visible_assignments
from .kinescope_manifest import read_manifest
from .loader_types import DraftLessonSpec
from .task01 import SPECS as TASK01_SPECS
from .task04 import SPECS as TASK04_SPECS
from .task05 import SPECS as TASK05_SPECS
from .task06 import SPECS as TASK06_SPECS
from .task07 import SPECS as TASK07_SPECS
from .task08 import SPECS as TASK08_SPECS
from .task09 import SPECS as TASK09_SPECS
from .task10 import SPECS as TASK10_SPECS
from .task11 import SPECS as TASK11_SPECS


BLOCK_TITLE = "Конспект"

_TASK12_NODE_CODES = frozenset(spec.node_code for spec in TASK12_LESSON_SPECS)

# These two drafts were produced by the first version of the loader.  Their
# theory now belongs to the task-4 lessons on the same nodes.  Keeping the
# exact old body here lets us remove only untouched loader-owned drafts; a
# methodist-edited draft is reported and preserved.
_OBSOLETE_DRAFTS_BY_TASK: dict[int, tuple[tuple[str, str, str], ...]] = {
    5: (
        (
            "SK-MA-0120",
            "ЕГЭ №5 · Классическая вероятность",
            """Если случайный опыт имеет `n` равновозможных исходов и событию `A`
благоприятствуют `m` из них, то

`P(A) = m/n`.

Вероятность принимает значения от `0` до `1` включительно:

`0 ≤ P(A) ≤ 1`.

Событие, которое охватывает все возможные исходы, имеет вероятность `1`.
""".strip(),
        ),
        (
            "SK-MA-0130",
            "ЕГЭ №5 · Противоположное событие",
            """Событие `Ā` противоположно событию `A`: оно происходит тогда, когда
событие `A` не происходит.

Их вероятности в сумме дают `1`, поэтому

`P(Ā) = 1 − P(A)`.
""".strip(),
        ),
    ),
}

# New task modules only need to export SPECS and be registered here.
SPECS_BY_TASK: dict[int, tuple[DraftLessonSpec, ...]] = {
    1: TASK01_SPECS,
    4: TASK04_SPECS,
    5: TASK05_SPECS,
    6: TASK06_SPECS,
    7: TASK07_SPECS,
    8: TASK08_SPECS,
    9: TASK09_SPECS,
    10: TASK10_SPECS,
    11: TASK11_SPECS,
}

# ege2027.SKILLS is already transformed by approved_skill_numbers().  Using
# that result avoids applying the draft-to-approved conversion twice when
# future modules add tasks whose numbers moved in the final 2027 format.
_APPROVED_NUMBERS_BY_CODE = {
    skill["code"]: frozenset(skill["ege_task_numbers"]) for skill in SKILLS
}


@dataclass
class LessonTaskReport:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped_published: int = 0
    removed_obsolete_drafts: int = 0
    preserved_obsolete_lessons: int = 0
    published: int = 0
    videos_assigned: int = 0


@dataclass(frozen=True)
class NotReadyLesson:
    task_number: int
    node_code: str
    title: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class PublishedWithGapsLesson:
    task_number: int
    node_code: str
    title: str
    reasons: tuple[str, ...]


@dataclass
class Part1LessonLoadReport:
    by_task: dict[int, LessonTaskReport] = field(default_factory=dict)
    not_ready: list[NotReadyLesson] = field(default_factory=list)
    published_with_gaps: list[PublishedWithGapsLesson] = field(default_factory=list)

    @property
    def created(self) -> int:
        return sum(item.created for item in self.by_task.values())

    @property
    def updated(self) -> int:
        return sum(item.updated for item in self.by_task.values())

    @property
    def unchanged(self) -> int:
        return sum(item.unchanged for item in self.by_task.values())

    @property
    def skipped_published(self) -> int:
        return sum(item.skipped_published for item in self.by_task.values())

    @property
    def removed_obsolete_drafts(self) -> int:
        return sum(item.removed_obsolete_drafts for item in self.by_task.values())

    @property
    def preserved_obsolete_lessons(self) -> int:
        return sum(item.preserved_obsolete_lessons for item in self.by_task.values())

    @property
    def published(self) -> int:
        return sum(item.published for item in self.by_task.values())

    @property
    def videos_assigned(self) -> int:
        return sum(item.videos_assigned for item in self.by_task.values())

    def lines(self) -> list[str]:
        lines = [
            (
                f"Уроки части 1: создано {self.created}, обновлено {self.updated}, "
                f"без изменений {self.unchanged}, уже у методиста "
                f"{self.skipped_published}, удалено устаревших черновиков "
                f"{self.removed_obsolete_drafts}, сохранено доработанных или "
                f"нечерновых устаревших уроков {self.preserved_obsolete_lessons}."
                f" Опубликовано уроков {self.published}, видео "
                f"проставлено {self.videos_assigned}."
            )
        ]
        lines.extend(
            f"№{number}: создано {counts.created}, обновлено {counts.updated}, "
            f"без изменений {counts.unchanged}, уже у методиста "
            f"{counts.skipped_published}, удалено устаревших черновиков "
            f"{counts.removed_obsolete_drafts}, сохранено устаревших уроков "
            f"{counts.preserved_obsolete_lessons}, опубликовано уроков "
            f"{counts.published}, видео проставлено {counts.videos_assigned}."
            for number, counts in sorted(self.by_task.items())
        )
        if self.not_ready:
            lines.append("Не готовы к публикации:")
            lines.extend(
                f"- №{item.task_number} · {item.node_code} · {item.title}: "
                + ", ".join(item.reasons)
                for item in self.not_ready
            )
        if self.published_with_gaps:
            lines.append("Опубликованы с недостающими материалами:")
            lines.extend(
                f"- №{item.task_number} · {item.node_code} · {item.title}: "
                + ", ".join(item.reasons)
                for item in self.published_with_gaps
            )
        return lines


def _selected_specs(
    task_numbers: Iterable[int] | None,
) -> tuple[tuple[int, ...], tuple[DraftLessonSpec, ...]]:
    _validate_registry()
    selected = (
        tuple(sorted(SPECS_BY_TASK))
        if task_numbers is None
        else tuple(sorted(set(task_numbers)))
    )
    unknown = [number for number in selected if number not in SPECS_BY_TASK]
    if unknown:
        raise ValidationError(
            "Нет черновых уроков для заданий: " + ", ".join(map(str, unknown))
        )
    return selected, tuple(
        spec for number in selected for spec in SPECS_BY_TASK[number]
    )


def _validate_registry() -> None:
    errors: list[str] = []
    seen_titles: set[tuple[str, str]] = set()
    spec_counts_by_node: dict[str, int] = {}
    for task_number, specs in SPECS_BY_TASK.items():
        for spec in specs:
            if spec.task_number != task_number:
                errors.append(
                    f"{spec.title}: номер {spec.task_number} не совпадает с ключом "
                    f"реестра {task_number}"
                )
            key = (spec.node_code, spec.title)
            if key in seen_titles:
                errors.append(
                    f"{spec.node_code}: заголовок «{spec.title}» повторяется в реестре"
                )
            seen_titles.add(key)
            spec_counts_by_node[spec.node_code] = (
                spec_counts_by_node.get(spec.node_code, 0) + 1
            )

    duplicate_codes = sorted(
        code
        for code, count in spec_counts_by_node.items()
        if count > 1
    )
    if duplicate_codes:
        errors.append(
            "узлы встречаются более чем в одном уроке части 1: "
            + ", ".join(duplicate_codes)
        )

    task12_conflicts = sorted(spec_counts_by_node.keys() & _TASK12_NODE_CODES)
    if task12_conflicts:
        errors.append(
            "узлы уже заняты уроками задания №12: "
            + ", ".join(task12_conflicts)
        )
    if errors:
        raise ValidationError(errors)


def _has_related_content(lesson: Lesson) -> bool:
    """Return whether deleting the lesson could discard or detach user data."""
    for relation in lesson._meta.related_objects:
        accessor = relation.get_accessor_name()
        if accessor == "theory_blocks":
            continue
        if relation.one_to_one:
            try:
                getattr(lesson, accessor)
            except relation.related_model.DoesNotExist:
                continue
            return True
        if getattr(lesson, accessor).exists():
            return True
    return False


def _remove_untouched_obsolete_drafts(
    selected: tuple[int, ...], report: Part1LessonLoadReport
) -> None:
    for task_number in selected:
        counts = report.by_task[task_number]
        for node_code, title, old_body in _OBSOLETE_DRAFTS_BY_TASK.get(
            task_number, ()
        ):
            lessons = Lesson.objects.filter(node__code=node_code, title=title)
            for lesson in lessons:
                blocks = list(lesson.theory_blocks.all())
                untouched = (
                    lesson.status == Lesson.Status.DRAFT
                    and lesson.order == task_number
                    and not lesson.video_url.strip()
                    and lesson.video_duration_minutes is None
                    and lesson.published_at is None
                    and len(blocks) == 1
                    and blocks[0].title == BLOCK_TITLE
                    and blocks[0].body.strip() == old_body
                    and not _has_related_content(lesson)
                )
                if not untouched:
                    counts.preserved_obsolete_lessons += 1
                    continue
                lesson.delete()
                counts.removed_obsolete_drafts += 1


def video_upload_checklist(
    task_numbers: Iterable[int] | None = None,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Return the Disk-relative video files listed for each lesson title."""
    _selected, specs = _selected_specs(task_numbers)
    return tuple((spec.title, spec.video_files) for spec in specs)


def lesson_readiness(spec: DraftLessonSpec) -> tuple[bool, list[str]]:
    """Return whether the draft has a finished video and student-visible tasks."""
    reasons: list[str] = []
    if not spec.video_files:
        reasons.append("нет готового видео")
    has_tasks = visible_assignments().filter(
        skill_tags__node__code=spec.node_code
    ).exists()
    if not has_tasks:
        reasons.append("нет задач в банке")
    return not reasons, reasons


def _validate_specs(
    specs: tuple[DraftLessonSpec, ...],
) -> dict[str, KnowledgeNode]:
    errors: list[str] = []
    codes = {spec.node_code for spec in specs}
    nodes = KnowledgeNode.objects.filter(code__in=codes).in_bulk(field_name="code")

    for spec in specs:
        if not spec.body.strip():
            errors.append(f"{spec.title or spec.node_code}: пустой конспект")
        node = nodes.get(spec.node_code)
        if node is None:
            errors.append(f"не найден узел {spec.node_code} для «{spec.title}»")
            continue
        if node.is_group:
            errors.append(f"{spec.node_code}: урок нельзя привязать к папке навыков")
            continue
        if spec.task_number not in set(node.ege_task_numbers or []):
            errors.append(
                f"{spec.node_code}: в загруженном графе нет утверждённого задания "
                f"№{spec.task_number}"
            )
        approved_numbers = _APPROVED_NUMBERS_BY_CODE.get(spec.node_code, frozenset())
        if spec.task_number not in approved_numbers:
            errors.append(
                f"{spec.node_code}: разметка approved_skill_numbers не подтверждает "
                f"задание №{spec.task_number}"
            )

    if specs:
        pairs = {(nodes[spec.node_code].pk, spec.title) for spec in specs if spec.node_code in nodes}
        node_ids = {node_id for node_id, _title in pairs}
        titles = {title for _node_id, title in pairs}
        duplicates = (
            Lesson.objects.filter(node_id__in=node_ids, title__in=titles)
            .values("node_id", "title")
            .annotate(total=Count("id"))
            .filter(total__gt=1)
        )
        for duplicate in duplicates:
            if (duplicate["node_id"], duplicate["title"]) in pairs:
                errors.append(
                    f"в базе несколько уроков «{duplicate['title']}» на одном узле"
                )

    if errors:
        raise ValidationError(errors)
    return nodes


def _sync_primary_video(
    lesson: Lesson,
    spec: DraftLessonSpec,
    manifest: dict[str, str],
) -> bool:
    """Apply the versioned primary-video id without replacing editorial links."""
    if not spec.video_files:
        return False
    video_id = manifest.get(spec.video_files[0], "").strip()
    if not video_id:
        return False
    can_update = lesson.status == Lesson.Status.DRAFT or not lesson.video_url.strip()
    if not can_update:
        return False
    if (
        lesson.video_provider == Lesson.VideoProvider.KINESCOPE
        and lesson.video_url == video_id
    ):
        return False
    lesson.video_provider = Lesson.VideoProvider.KINESCOPE
    lesson.video_url = video_id
    lesson.full_clean()
    lesson.save(update_fields=["video_provider", "video_url"])
    return True


@transaction.atomic
def load_part1_lessons(
    task_numbers: Iterable[int] | None = None,
    *,
    publish_ready: bool = False,
    publish_all: bool = False,
) -> Part1LessonLoadReport:
    """Create or refresh loader-owned blocks and optionally publish drafts."""
    if publish_ready and publish_all:
        raise ValidationError(
            "Параметры --publish-ready и --publish-all взаимоисключающие."
        )
    selected, specs = _selected_specs(task_numbers)
    nodes = _validate_specs(specs)
    manifest = read_manifest()
    report = Part1LessonLoadReport(
        by_task={number: LessonTaskReport() for number in selected}
    )
    _remove_untouched_obsolete_drafts(selected, report)

    for spec in specs:
        counts = report.by_task[spec.task_number]
        lesson = Lesson.objects.filter(
            node=nodes[spec.node_code], title=spec.title
        ).first()
        created = lesson is None
        if created:
            lesson = Lesson.objects.create(
                node=nodes[spec.node_code],
                title=spec.title,
                order=spec.task_number,
                status=Lesson.Status.DRAFT,
            )

        if _sync_primary_video(lesson, spec, manifest):
            counts.videos_assigned += 1

        if lesson.status != Lesson.Status.DRAFT:
            counts.skipped_published += 1
            continue

        body = spec.body.strip()
        blocks = list(
            TheoryBlock.objects.filter(lesson=lesson, title=BLOCK_TITLE).order_by("pk")
        )
        changed = False
        if not blocks:
            TheoryBlock.objects.create(
                lesson=lesson, title=BLOCK_TITLE, body=body, order=0
            )
            changed = True
        else:
            owned_block = blocks[0]
            if owned_block.body != body:
                owned_block.body = body
                owned_block.save(update_fields=["body"])
                changed = True
            if len(blocks) > 1:
                TheoryBlock.objects.filter(pk__in=[block.pk for block in blocks[1:]]).delete()
                changed = True

        if created:
            counts.created += 1
        elif changed:
            counts.updated += 1
        else:
            counts.unchanged += 1

    if publish_ready or publish_all:
        for spec in specs:
            lesson = Lesson.objects.get(
                node=nodes[spec.node_code], title=spec.title
            )
            if lesson.status != Lesson.Status.DRAFT:
                continue
            ready, reasons = lesson_readiness(spec)
            if publish_ready and not ready:
                report.not_ready.append(
                    NotReadyLesson(
                        task_number=spec.task_number,
                        node_code=spec.node_code,
                        title=spec.title,
                        reasons=tuple(reasons),
                    )
                )
                continue
            publish_lesson(lesson)
            report.by_task[spec.task_number].published += 1
            if publish_all and reasons:
                report.published_with_gaps.append(
                    PublishedWithGapsLesson(
                        task_number=spec.task_number,
                        node_code=spec.node_code,
                        title=spec.title,
                        reasons=tuple(
                            {
                                "нет готового видео": "опубликовано без видео",
                                "нет задач в банке": (
                                    "опубликовано без задач в банке"
                                ),
                            }[reason]
                            for reason in reasons
                        ),
                    )
                )

    return report


__all__ = (
    "BLOCK_TITLE",
    "DraftLessonSpec",
    "LessonTaskReport",
    "NotReadyLesson",
    "Part1LessonLoadReport",
    "PublishedWithGapsLesson",
    "SPECS_BY_TASK",
    "lesson_readiness",
    "load_part1_lessons",
    "video_upload_checklist",
)
