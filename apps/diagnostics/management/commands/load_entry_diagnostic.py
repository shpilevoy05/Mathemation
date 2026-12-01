from collections import Counter

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.content.models import Assignment, AssignmentSkillTag
from apps.knowledge.models import KnowledgeNode

from ... import entry_set
from ...models import DiagnosticTest


class Command(BaseCommand):
    help = "Создаёт утверждённую входную диагностику из банка WBS."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Проверить и показать результат, не сохраняя изменения.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        refs = entry_set.TASK_REFS
        try:
            estimate = entry_set.estimated_minutes(refs)
        except (KeyError, ValueError) as error:
            raise CommandError(str(error)) from error
        if estimate > entry_set.BUDGET_MINUTES:
            raise CommandError(
                f"Оценка времени {estimate} мин превышает бюджет "
                f"{entry_set.BUDGET_MINUTES} мин."
            )

        assignments_by_ref = {
            assignment.source_ref: assignment
            for assignment in Assignment.objects.filter(source_ref__in=refs)
        }
        missing = [ref for ref in refs if ref not in assignments_by_ref]
        if missing:
            raise CommandError(
                "В банке нет задач: " + ", ".join(missing)
                + ". Сначала загрузите банк WBS."
            )

        diagnostic, _created = DiagnosticTest.objects.update_or_create(
            title=entry_set.ENTRY_DIAGNOSTIC_TITLE,
            defaults={"is_active": True},
        )
        diagnostic.assignments.set(assignments_by_ref.values())

        skill_count = (
            AssignmentSkillTag.objects.filter(
                assignment__source_ref__in=refs,
                node__node_type=KnowledgeNode.NodeType.ATOMIC,
            )
            .values("node_id")
            .distinct()
            .count()
        )
        counts = Counter(entry_set.ege_number(ref) for ref in refs)
        per_number = ", ".join(
            f"№{number}: {count}" for number, count in sorted(counts.items())
        )
        self.stdout.write(
            f"Входная диагностика: {len(refs)} задач, {estimate} мин, "
            f"{skill_count} атомарных навыков."
        )
        self.stdout.write(f"По номерам: {per_number}.")
        if options["dry_run"]:
            transaction.set_rollback(True)
            self.stdout.write("Сухой прогон: изменения не сохранены.")
        else:
            self.stdout.write(self.style.SUCCESS("Входная диагностика загружена."))
