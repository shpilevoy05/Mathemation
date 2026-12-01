from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from apps.knowledge.markup_loader import load_markup

from .api import AssignmentSerializer
from .models import Assignment, Lesson, TheoryBlock
from .task12_lessons import BLOCK_TITLE


class LoadTask12MaterialsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        load_markup("ege2027")

    def test_dry_run_rolls_back_both_theory_and_practice(self):
        call_command("load_task12_materials", "--dry-run", stdout=StringIO())
        self.assertFalse(Assignment.objects.exists())
        self.assertFalse(Lesson.objects.exists())
        self.assertFalse(TheoryBlock.objects.exists())

    def test_publishes_practice_and_theory_once_without_exposing_answers(self):
        call_command("load_task12_materials", stdout=StringIO())
        lesson = Lesson.objects.get(node__code="SK-MA-0289")
        published_at = lesson.published_at
        extra = TheoryBlock.objects.create(lesson=lesson, title="Свой блок", body="Дополнение")

        call_command("load_task12_materials", stdout=StringIO())
        lesson.refresh_from_db()
        self.assertEqual(lesson.status, Lesson.Status.PUBLISHED)
        self.assertEqual(lesson.published_at, published_at)
        self.assertEqual(Lesson.objects.count(), 15)
        self.assertEqual(TheoryBlock.objects.filter(title=BLOCK_TITLE).count(), 15)
        self.assertTrue(lesson.theory_blocks.filter(pk=extra.pk, body="Дополнение").exists())
        self.assertFalse(lesson.assignments.exists())

        self.assertEqual(Assignment.objects.count(), 16)
        task = Assignment.objects.get(source_ref="NOTE-N12-P21")
        self.assertTrue(task.check_answer("11"))
        self.assertFalse(task.check_answer("64"))
        payload = AssignmentSerializer(task).data
        self.assertNotIn("correct_answer", payload)
        self.assertNotIn("reference_solution", payload)

    def test_rerun_keeps_methodist_edit_in_published_lesson(self):
        call_command("load_task12_materials", stdout=StringIO())
        lesson = Lesson.objects.get(node__code="SK-MA-0289")
        block = lesson.theory_blocks.get(title=BLOCK_TITLE)
        block.body = "Правка методиста"
        block.save(update_fields=["body"])

        call_command("load_task12_materials", stdout=StringIO())

        block.refresh_from_db()
        self.assertEqual(block.body, "Правка методиста")

    def test_rerun_restores_spec_body_for_draft_lesson(self):
        call_command("load_task12_materials", stdout=StringIO())
        lesson = Lesson.objects.get(node__code="SK-MA-0289")
        block = lesson.theory_blocks.get(title=BLOCK_TITLE)
        spec_body = block.body
        block.body = "Устаревший черновик"
        block.save(update_fields=["body"])
        lesson.status = Lesson.Status.DRAFT
        lesson.save(update_fields=["status"])

        call_command("load_task12_materials", stdout=StringIO())

        lesson.refresh_from_db()
        block.refresh_from_db()
        self.assertEqual(lesson.status, Lesson.Status.DRAFT)
        self.assertEqual(block.body, spec_body)

    def test_rerun_keeps_archived_lesson_untouched(self):
        call_command("load_task12_materials", stdout=StringIO())
        lesson = Lesson.objects.get(node__code="SK-MA-0289")
        published_at = lesson.published_at
        block = lesson.theory_blocks.get(title=BLOCK_TITLE)
        block.body = "Архивная редакция"
        block.save(update_fields=["body"])
        lesson.status = Lesson.Status.ARCHIVED
        lesson.save(update_fields=["status"])

        call_command("load_task12_materials", stdout=StringIO())

        lesson.refresh_from_db()
        block.refresh_from_db()
        self.assertEqual(lesson.status, Lesson.Status.ARCHIVED)
        self.assertEqual(lesson.published_at, published_at)
        self.assertEqual(block.body, "Архивная редакция")
