from django.core.management.base import BaseCommand, CommandError

from apps.content.wbs_loader import (
    FigureValidationError,
    MissingKnowledgeNodesError,
    load_wbs_assignments,
)


class Command(BaseCommand):
    help = "Загружает методический банк WBS заданий ЕГЭ."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Показать изменения, не сохраняя их.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        try:
            report = load_wbs_assignments(dry_run=dry_run)
        except MissingKnowledgeNodesError as error:
            raise CommandError(
                "В графе знаний отсутствуют узлы: " + ", ".join(error.codes)
                + ". Сначала выполните load_markup."
            ) from error
        except FigureValidationError as error:
            raise CommandError("Некорректные рисунки: " + "; ".join(error.errors)) from error
        for line in report.lines():
            self.stdout.write(line)
        if dry_run:
            self.stdout.write("Сухой прогон: изменения не сохранены.")
        else:
            self.stdout.write(self.style.SUCCESS("Банк заданий WBS загружен."))
