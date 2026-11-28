"""Load draft theory lessons for approved part-1 exam tasks."""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.content.part1_lessons import (
    load_part1_lessons,
    video_upload_checklist,
)
from apps.content.part1_lessons.kinescope_manifest import read_manifest


class Command(BaseCommand):
    help = "Загружает черновики конспектов для заданий первой части ЕГЭ."

    def add_arguments(self, parser):
        parser.add_argument(
            "--task",
            action="append",
            type=int,
            dest="task_numbers",
            help="Ограничить загрузку номером задания; параметр можно повторять.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Показать отчёт и откатить изменения.",
        )
        parser.add_argument(
            "--video-checklist",
            action="store_true",
            help="Вывести пути видео для загрузки и ничего не менять.",
        )
        parser.add_argument(
            "--publish-ready",
            action="store_true",
            help=(
                "Опубликовать черновики, у которых есть готовое видео и "
                "доступные ученику задачи."
            ),
        )
        parser.add_argument(
            "--publish-all",
            action="store_true",
            help=(
                "Опубликовать все загруженные черновики, даже если для них "
                "нет готового видео или доступных ученику задач."
            ),
        )

    @transaction.atomic
    def handle(self, *args, **options):
        task_numbers = options["task_numbers"]
        if options["publish_ready"] and options["publish_all"]:
            raise CommandError(
                "Параметры --publish-ready и --publish-all взаимоисключающие."
            )
        try:
            if options["video_checklist"]:
                checklist = video_upload_checklist(task_numbers)
                manifest = read_manifest()
                self.stdout.write("Видео для загрузки:")
                for title, files in checklist:
                    self.stdout.write(f"- {title}")
                    if files:
                        for path in files:
                            mark = "есть ID" if manifest.get(path) else "нет ID"
                            self.stdout.write(f"  - [{mark}] {path}")
                    else:
                        self.stdout.write("  - видео не указано")
                return

            report = load_part1_lessons(
                task_numbers,
                publish_ready=options["publish_ready"],
                publish_all=options["publish_all"],
            )
        except ValidationError as error:
            raise CommandError(
                "Уроки части 1 не загружены. " + "; ".join(error.messages)
            ) from error

        for line in report.lines():
            self.stdout.write(line)
        if options["dry_run"]:
            transaction.set_rollback(True)
            self.stdout.write("Сухой прогон: изменения не сохранены.")
        else:
            if options["publish_all"]:
                message = "Уроки части 1 загружены и опубликованы."
            elif options["publish_ready"]:
                message = "Уроки части 1 загружены; готовые уроки опубликованы."
            else:
                message = "Черновики уроков части 1 загружены."
            self.stdout.write(self.style.SUCCESS(message))
