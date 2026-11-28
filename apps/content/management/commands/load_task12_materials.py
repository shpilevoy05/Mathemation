"""Load the verified practice and theory from the task 12 notes."""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.content.task12_lessons import load_task12_lessons
from apps.content.wbs_loader import MissingKnowledgeNodesError, load_wbs_assignments


class Command(BaseCommand):
    help = "Загружает проверенные задачи и конспекты для задания ЕГЭ №12."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            assignments = load_wbs_assignments(task_number=12)
            lessons = load_task12_lessons()
        except (MissingKnowledgeNodesError, ValidationError) as error:
            raise CommandError(f"Материалы №12 не загружены. {error}") from error

        for line in assignments.lines():
            self.stdout.write(line)
        self.stdout.write(f"Уроков №12 в разметке: {len(lessons)}.")
        if options["dry_run"]:
            transaction.set_rollback(True)
            self.stdout.write("Сухой прогон: изменения не сохранены.")
        else:
            self.stdout.write(self.style.SUCCESS("Материалы №12 загружены."))
