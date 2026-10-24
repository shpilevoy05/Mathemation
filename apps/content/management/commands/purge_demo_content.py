from django.core.management.base import BaseCommand, CommandError

from apps.content.demo_cleanup import (
    UnsafeProtectedObjectsError,
    build_purge_plan,
    execute_purge,
)


class Command(BaseCommand):
    help = "Удаляет данные старого seed_demo только после явного --yes."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Показать план удаления, не изменяя базу.",
        )
        parser.add_argument(
            "--yes", action="store_true",
            help="Подтвердить необратимое удаление демо-данных.",
        )

    def handle(self, *args, **options):
        try:
            plan = build_purge_plan()
        except UnsafeProtectedObjectsError as error:
            raise CommandError(str(error)) from error
        self._write_plan(plan)
        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("Сухой прогон: база не изменена."))
            return
        if not options["yes"]:
            raise CommandError(
                "Удаление не выполнено. Сначала проверьте --dry-run, "
                "затем повторите команду с --yes."
            )

        try:
            deleted = execute_purge()
        except UnsafeProtectedObjectsError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(self.style.SUCCESS("Демо-данные удалены одной транзакцией."))
        self._write_rebuild_hint(deleted.rebuild_student_ids)

    def _write_plan(self, plan):
        self.stdout.write("План удаления демо-данных (полный граф Collector):")
        for label, count in plan.object_counts.items():
            self.stdout.write(f"  {label}: {count}")
        self.stdout.write(
            "  Ученики с активным планом, требующим пересборки: "
            f"{len(plan.rebuild_student_ids)}"
        )
        self.stdout.write(
            "TheoryQuestion определяется по точному тексту вопроса старого BANK "
            "(у старого загрузчика не было отдельного маркера)."
        )

    def _write_rebuild_hint(self, student_ids):
        if not student_ids:
            self.stdout.write("Активные учебные планы не требуют пересборки.")
            return
        ids = ",".join(str(pk) for pk in student_ids)
        self.stdout.write(self.style.WARNING(
            f"Нужно пересобрать планы учеников: {len(student_ids)} (id: {ids})."
        ))
        self.stdout.write(
            "Автоматической пересборки нет. Используйте apps.planning.services."
            "build_study_plan(student, reason='manual') для перечисленных учеников."
        )
