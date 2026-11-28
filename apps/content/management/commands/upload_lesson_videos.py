"""Upload part-1 lesson videos to Kinescope."""

from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.content.kinescope_upload import upload_lesson_videos
from apps.content.part1_lessons import load_part1_lessons


class Command(BaseCommand):
    help = "Загружает основные видео уроков первой части в Kinescope."

    def add_arguments(self, parser):
        parser.add_argument(
            "--source-root",
            type=Path,
            required=True,
            help="Локальная корневая папка курса с видео.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Показать файлы и размеры, ничего не отправляя и не меняя.",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            dest="include_all",
            help="Включить основные видео всех спецификаций, не только опубликованных.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            help="Обработать не более N ещё не загруженных файлов.",
        )

    def handle(self, *args, **options):
        token = settings.KINESCOPE_API_TOKEN
        parent_id = settings.KINESCOPE_PARENT_ID
        missing = [
            name
            for name, value in (
                ("KINESCOPE_API_TOKEN", token),
                ("KINESCOPE_PARENT_ID", parent_id),
            )
            if not value
        ]
        if missing:
            raise CommandError(
                "Не заданы " + ", ".join(missing) + ". Ничего не загружено."
            )

        source_root = options["source_root"]
        if not source_root.exists() or not source_root.is_dir():
            raise CommandError(f"Папка с видео не найдена: {source_root}")
        limit = options["limit"]
        if limit is not None and limit <= 0:
            raise CommandError("--limit должен быть положительным целым числом.")

        try:
            report = upload_lesson_videos(
                source_root=source_root,
                token=token,
                parent_id=parent_id,
                dry_run=options["dry_run"],
                include_all=options["include_all"],
                limit=limit,
            )
        except (OSError, ValueError) as error:
            raise CommandError(
                f"Не удалось обработать манифест видео: {error}"
            ) from error

        for line in report.lines():
            self.stdout.write(line)

        if options["dry_run"]:
            self.stdout.write("Сухой прогон: файлы не отправлялись, данные не изменены.")
            return

        try:
            lessons_report = load_part1_lessons()
        except ValidationError as error:
            raise CommandError(
                "Видео загружены, но уроки части 1 не обновлены: "
                + "; ".join(error.messages)
            ) from error
        for line in lessons_report.lines():
            self.stdout.write(line)
        self.stdout.write(self.style.SUCCESS("Загрузка видео завершена."))
