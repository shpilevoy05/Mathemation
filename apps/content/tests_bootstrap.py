from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from apps.accounts.models import User
from apps.billing.models import PaymentMethod, Tariff
from apps.content.models import Assignment, Homework, Lesson
from apps.content.part1_lessons import SPECS_BY_TASK
from apps.diagnostics.models import DiagnosticTest
from apps.economy.models import ShopItem
from apps.exams.models import ExamProfile
from apps.exams.models import ExamTaskSkill
from apps.expert_review.models import ExpertReviewRequest
from apps.knowledge.models import KnowledgeNode
from apps.mocks.models import MockExam
from apps.planning.models import Trajectory
from apps.practice.models import Attempt


class BootstrapReferenceCommandTests(TestCase):
    def setUp(self):
        manifest_patch = patch(
            "apps.content.part1_lessons.loader.read_manifest",
            return_value={},
        )
        manifest_patch.start()
        self.addCleanup(manifest_patch.stop)

    def test_dry_run_prints_plan_and_changes_nothing(self):
        output = StringIO()
        before = (
            KnowledgeNode.objects.count(),
            Trajectory.objects.count(),
            ExamProfile.objects.count(),
            Tariff.objects.count(),
            PaymentMethod.objects.count(),
            ShopItem.objects.count(),
            Assignment.objects.count(),
            Lesson.objects.count(),
        )

        call_command("bootstrap_reference", "--dry-run", stdout=output)

        self.assertIn("Будут созданы", output.getvalue())
        self.assertIn("Сухой прогон: изменения не сохранены", output.getvalue())
        self.assertEqual(
            before,
            (
                KnowledgeNode.objects.count(),
                Trajectory.objects.count(),
                ExamProfile.objects.count(),
                Tariff.objects.count(),
                PaymentMethod.objects.count(),
                ShopItem.objects.count(),
                Assignment.objects.count(),
                Lesson.objects.count(),
            ),
        )
        self.assertFalse(User.objects.exists())
        self.assertFalse(Lesson.objects.exists())

    def test_creates_only_reference_data_and_is_idempotent(self):
        call_command("bootstrap_reference", stdout=StringIO())
        counts = (
            KnowledgeNode.objects.count(),
            Trajectory.objects.count(),
            ExamProfile.objects.count(),
            Tariff.objects.count(),
            PaymentMethod.objects.count(),
            ShopItem.objects.count(),
            Assignment.objects.count(),
            Lesson.objects.count(),
        )

        call_command("bootstrap_reference", stdout=StringIO())

        self.assertEqual(
            counts,
            (
                KnowledgeNode.objects.count(),
                Trajectory.objects.count(),
                ExamProfile.objects.count(),
                Tariff.objects.count(),
                PaymentMethod.objects.count(),
                ShopItem.objects.count(),
                Assignment.objects.count(),
                Lesson.objects.count(),
            ),
        )
        self.assertTrue(all(count > 0 for count in counts))
        self.assertEqual(Assignment.objects.exclude(source_ref="").count(), 528)
        draft_count = sum(len(specs) for specs in SPECS_BY_TASK.values())
        self.assertEqual(Lesson.objects.count(), 15 + draft_count)
        self.assertEqual(
            Lesson.objects.filter(status=Lesson.Status.PUBLISHED).count(), 15
        )
        self.assertEqual(
            Lesson.objects.filter(status=Lesson.Status.DRAFT).count(), draft_count
        )
        # The blueprint is loaded after markup, so links reflect the unified
        # EGE-2027 task-number metadata rather than an empty/legacy graph.
        self.assertTrue(
            ExamTaskSkill.objects.filter(
                task__number=1, node__code="SK-MA-0068"
            ).exists()
        )
        self.assertFalse(User.objects.exists())
        self.assertFalse(Attempt.objects.exists())
        self.assertFalse(ExpertReviewRequest.objects.exists())
        self.assertFalse(Homework.objects.exists())
        self.assertEqual(
            DiagnosticTest.objects.get(title="Входная диагностика").assignments.count(),
            38,
        )
        self.assertFalse(MockExam.objects.exists())

    def test_manifest_video_survives_fresh_bootstrap_and_publish_ready(self):
        spec = SPECS_BY_TASK[4][0]
        manifest = {spec.video_files[0]: "fresh-video-id"}

        with patch(
            "apps.content.part1_lessons.loader.read_manifest",
            return_value=manifest,
        ):
            call_command("bootstrap_reference", stdout=StringIO())
            call_command(
                "load_part1_lessons",
                "--publish-ready",
                stdout=StringIO(),
            )

        lesson = Lesson.objects.get(node__code=spec.node_code, title=spec.title)
        self.assertEqual(lesson.status, Lesson.Status.PUBLISHED)
        self.assertEqual(lesson.video_provider, Lesson.VideoProvider.KINESCOPE)
        self.assertEqual(lesson.video_url, "fresh-video-id")
