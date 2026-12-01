from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from apps.content.models import Assignment
from apps.content.wbs_assignments import ASSIGNMENTS
from apps.content.wbs_loader import load_wbs_assignments
from apps.content.wbs_task_bank import TASKS
from apps.knowledge.markup_loader import load_markup
from apps.knowledge.tests import make_student
from apps.web.services import diagnostics_context

from .entry_set import (
    BUDGET_MINUTES,
    ENTRY_DIAGNOSTIC_TITLE,
    TASK_REFS,
    ege_number,
    estimated_minutes,
)
from .models import DiagnosticTest
from .services import diagnostic_assignments


class EntryDiagnosticDataTests(SimpleTestCase):
    def test_refs_exist_and_fit_the_budget_using_bank_task_numbers(self):
        bank_refs = {item["wbs_id"] for item in (*ASSIGNMENTS, *TASKS)}
        self.assertEqual(len(TASK_REFS), 38)
        self.assertEqual(set(TASK_REFS) - bank_refs, set())
        # The bank metadata determines the number after the 2027 format switch.
        self.assertEqual(ege_number("N11-019"), 11)
        self.assertEqual(estimated_minutes(TASK_REFS), 180)
        self.assertLessEqual(estimated_minutes(TASK_REFS), BUDGET_MINUTES)


class LoadEntryDiagnosticCommandTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        load_markup("ege2027")
        load_wbs_assignments()

    def test_command_is_idempotent_reports_and_preserves_owner_order(self):
        first = StringIO()
        call_command("load_entry_diagnostic", stdout=first)
        diagnostic = DiagnosticTest.objects.get(title=ENTRY_DIAGNOSTIC_TITLE)
        self.assertEqual(diagnostic.assignments.count(), 38)
        self.assertEqual(
            [item.source_ref for item in diagnostic_assignments(diagnostic)],
            list(TASK_REFS),
        )
        self.assertIn("38 задач, 180 мин", first.getvalue())
        self.assertIn("атомарных навыков", first.getvalue())
        self.assertIn("№11: 3", first.getvalue())

        second = StringIO()
        call_command("load_entry_diagnostic", stdout=second)
        self.assertEqual(
            DiagnosticTest.objects.filter(title=ENTRY_DIAGNOSTIC_TITLE).count(), 1
        )
        self.assertEqual(diagnostic.assignments.count(), 38)

    def test_command_fails_if_a_bank_assignment_is_missing(self):
        Assignment.objects.get(source_ref=TASK_REFS[0]).delete()
        with self.assertRaisesRegex(CommandError, TASK_REFS[0]):
            call_command("load_entry_diagnostic", stdout=StringIO())
        self.assertFalse(
            DiagnosticTest.objects.filter(title=ENTRY_DIAGNOSTIC_TITLE).exists()
        )

    def test_dry_run_rolls_back(self):
        output = StringIO()
        call_command("load_entry_diagnostic", "--dry-run", stdout=output)
        self.assertFalse(DiagnosticTest.objects.exists())
        self.assertIn("Сухой прогон", output.getvalue())

    def test_student_flow_selects_only_the_owner_approved_test(self):
        call_command("load_entry_diagnostic", stdout=StringIO())
        DiagnosticTest.objects.create(title="Другой срез", is_active=True)
        context = diagnostics_context(make_student("entry-flow"))
        self.assertEqual(len(context["tests"]), 1)
        self.assertEqual(context["tests"][0]["test"].title, ENTRY_DIAGNOSTIC_TITLE)
