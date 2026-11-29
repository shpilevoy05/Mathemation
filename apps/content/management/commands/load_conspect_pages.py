"""Synchronize methodist-selected PDF page images with lesson conspects."""

from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.content.models import ConspectPage, Lesson
from apps.content.part1_lessons import SPECS_BY_TASK
from apps.content.part1_lessons.conspect_selection import (
    flagged_pages_in_sources,
    select_conspect_pages,
)
from apps.content.webp import WebPHeaderError, webp_file_size


DEFAULT_PAGES_DIR = (
    Path(settings.BASE_DIR) / "apps" / "content" / "part1_lessons" / "conspect_pages"
)


def _file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _storage_sha256(storage, name: str) -> str:
    digest = sha256()
    with storage.open(name, "rb") as source:
        for chunk in iter(lambda: source.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _storage_name(source_key: str, source_page: int) -> str:
    return f"conspects/{source_key}/p{source_page:03}.webp"


@dataclass
class ConspectPagesReport:
    lessons_with_pages: int = 0
    total_pages: int = 0
    created: int = 0
    reordered: int = 0
    deleted: int = 0
    relinked: int = 0
    resized: int = 0
    files_written: int = 0
    archived_skipped: int = 0
    hidden_flagged: dict[str, set[int]] = field(
        default_factory=lambda: defaultdict(set)
    )
    missing_files: list[Path] = field(default_factory=list)
    lessons_without_pages: list[str] = field(default_factory=list)

    @property
    def changes(self) -> int:
        return (
            self.created
            + self.reordered
            + self.deleted
            + self.relinked
            + self.resized
            + self.files_written
        )

    def lines(self) -> list[str]:
        lines = [
            f"Уроков со страницами конспекта: {self.lessons_with_pages}.",
            f"Всего страниц конспекта: {self.total_pages}.",
            (
                f"Изменений: {self.changes} (создано {self.created}, "
                f"переупорядочено {self.reordered}, удалено {self.deleted}, "
                f"перепривязано {self.relinked}, размеров обновлено "
                f"{self.resized}, файлов записано {self.files_written})."
            ),
        ]
        if self.hidden_flagged:
            hidden = "; ".join(
                f"{key}: {', '.join(map(str, sorted(pages)))}"
                for key, pages in sorted(self.hidden_flagged.items())
            )
            lines.append(f"Скрыты страницы с известными ошибками: {hidden}.")
        else:
            lines.append("Скрытых страниц с известными ошибками: нет.")
        if self.lessons_without_pages:
            lines.append(
                "Уроки без страниц конспекта: "
                + ", ".join(sorted(set(self.lessons_without_pages)))
                + "."
            )
        else:
            lines.append("Уроков без страниц конспекта: нет.")
        if self.missing_files:
            lines.append("Отсутствующие WEBP-файлы (страницы пропущены):")
            lines.extend(f"- {path}" for path in self.missing_files)
        if self.archived_skipped:
            lines.append(f"Архивных уроков пропущено: {self.archived_skipped}.")
        return lines


def _sync_lesson(
    lesson: Lesson,
    selected: tuple[tuple[str, int], ...],
    pages_dir: Path,
    report: ConspectPagesReport,
    *,
    dry_run: bool,
) -> None:
    available: list[tuple[str, int, Path]] = []
    sizes: dict[Path, tuple[int, int]] = {}
    for source_key, source_page in selected:
        source_path = pages_dir / source_key / f"p{source_page:03}.webp"
        if not source_path.is_file():
            report.missing_files.append(source_path)
            continue
        try:
            sizes[source_path] = webp_file_size(source_path)
        except WebPHeaderError as error:
            raise CommandError(f"Не удалось прочитать WEBP {source_path}: {error}") from error
        available.append((source_key, source_page, source_path))

    if available:
        report.lessons_with_pages += 1
        report.total_pages += len(available)
    else:
        report.lessons_without_pages.append(lesson.node.code)

    current = {
        (page.source_key, page.source_page): page
        for page in lesson.conspect_pages.all()
    }
    desired_keys = {(key, page) for key, page, _path in available}
    storage = ConspectPage._meta.get_field("image").storage

    for order, (source_key, source_page, source_path) in enumerate(available, start=1):
        key = (source_key, source_page)
        page = current.get(key)
        target_name = _storage_name(source_key, source_page)
        storage_exists = storage.exists(target_name)
        needs_copy = not storage_exists
        if storage_exists:
            needs_copy = _storage_sha256(storage, target_name) != _file_sha256(source_path)
        if needs_copy:
            report.files_written += 1
            if not dry_run:
                if storage_exists:
                    storage.delete(target_name)
                with source_path.open("rb") as source:
                    saved_name = storage.save(target_name, File(source))
                if saved_name != target_name:
                    raise CommandError(
                        "Хранилище изменило имя страницы конспекта: "
                        f"{target_name} -> {saved_name}"
                    )

        width, height = sizes[source_path]
        if page is None:
            report.created += 1
            if not dry_run:
                ConspectPage.objects.create(
                    lesson=lesson,
                    image=target_name,
                    source_key=source_key,
                    source_page=source_page,
                    order=order,
                    width=width,
                    height=height,
                )
            continue

        update_fields = []
        if page.order != order:
            report.reordered += 1
            page.order = order
            update_fields.append("order")
        if page.image.name != target_name:
            report.relinked += 1
            page.image.name = target_name
            update_fields.append("image")
        if (page.width, page.height) != (width, height):
            report.resized += 1
            page.width, page.height = width, height
            update_fields += ["width", "height"]
        if needs_copy and "image" not in update_fields:
            update_fields.append("image")
        if update_fields and not dry_run:
            update_fields.append("updated_at")
            page.save(update_fields=update_fields)

    obsolete = [page for key, page in current.items() if key not in desired_keys]
    report.deleted += len(obsolete)
    if obsolete and not dry_run:
        ConspectPage.objects.filter(pk__in=[page.pk for page in obsolete]).delete()


class Command(BaseCommand):
    help = "Синхронизирует изображения страниц конспектов уроков части 1."

    def add_arguments(self, parser):
        parser.add_argument(
            "--task",
            action="append",
            type=int,
            dest="task_numbers",
            help="Ограничить синхронизацию номером задания; можно повторять.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Показать изменения, не меняя БД и файловое хранилище.",
        )
        parser.add_argument(
            "--pages-dir",
            type=Path,
            default=DEFAULT_PAGES_DIR,
            help="Каталог исходных WEBP-страниц.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        task_numbers = options["task_numbers"]
        selected_tasks = (
            tuple(sorted(SPECS_BY_TASK))
            if task_numbers is None
            else tuple(dict.fromkeys(task_numbers))
        )
        unknown = [number for number in selected_tasks if number not in SPECS_BY_TASK]
        if unknown:
            raise CommandError(
                "Нет уроков части 1 для заданий: " + ", ".join(map(str, unknown))
            )

        pages_dir = options["pages_dir"].resolve()
        report = ConspectPagesReport()
        for task_number in selected_tasks:
            for spec in SPECS_BY_TASK[task_number]:
                for source_key, source_page in flagged_pages_in_sources(spec):
                    report.hidden_flagged[source_key].add(source_page)
                lessons = Lesson.objects.filter(
                    node__code=spec.node_code,
                    title=spec.title,
                ).select_related("node")
                for lesson in lessons:
                    if lesson.status == Lesson.Status.ARCHIVED:
                        report.archived_skipped += 1
                        continue
                    _sync_lesson(
                        lesson,
                        select_conspect_pages(spec),
                        pages_dir,
                        report,
                        dry_run=options["dry_run"],
                    )

        for line in report.lines():
            self.stdout.write(line)
        if options["dry_run"]:
            self.stdout.write("Сухой прогон: изменения не сохранены.")
        else:
            self.stdout.write(self.style.SUCCESS("Страницы конспектов синхронизированы."))
