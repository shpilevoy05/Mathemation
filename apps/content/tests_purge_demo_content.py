from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.accounts.models import StudentProfile, User
from apps.billing.models import Promotion
from apps.content.models import (
    Assignment,
    AssignmentVersion,
    Lesson,
    SolutionPath,
    SolutionStep,
    TheoryBlock,
    TheoryQuestion,
)
from apps.content.wbs_loader import load_wbs_assignments
from apps.knowledge.markup_loader import load_markup
from apps.knowledge.models import KnowledgeDependency, KnowledgeNode, SkillMastery, TopicCluster
from apps.planning.models import StudyPlan, StudyPlanItem
from apps.practice.models import Attempt


class PurgeDemoContentCommandTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        load_markup("ege2027")
        load_wbs_assignments()

        demo_cluster = TopicCluster.objects.create(title="Функции и графики")
        vectors_cluster = TopicCluster.objects.get(title="Векторы")
        cls.demo_node = KnowledgeNode.objects.create(
            code="frac-powers", title="Дроби и степени", cluster=demo_cluster
        )
        cls.shared_title_demo_node = KnowledgeNode.objects.create(
            code="vectors", title="Векторы и действия с ними", cluster=vectors_cluster
        )
        KnowledgeDependency.objects.create(
            node=cls.shared_title_demo_node, prerequisite=cls.demo_node
        )
        lesson = Lesson.objects.create(
            node=cls.demo_node, title=f"Урок: {cls.demo_node.title}"
        )
        TheoryBlock.objects.create(lesson=lesson, title="Коротко", body="Демо")
        cls.demo_assignment = Assignment.objects.create(
            lesson=lesson, title="Степени", statement="Демо", correct_answer="1"
        )
        cls.wbs_assignment = Assignment.objects.exclude(source_ref="").first()
        TheoryQuestion.objects.create(
            cluster=demo_cluster,
            prompt="Чему равен log₂ 8?",
            correct_answer="3",
        )
        Promotion.objects.create(title="Старт", code="START10", value=10)

        user = User.objects.create_user(username="purge-student", role=User.Role.STUDENT)
        student = StudentProfile.objects.create(user=user)
        cls.student = student
        SkillMastery.objects.create(student=student, node=cls.demo_node, mastery=50)
        plan = StudyPlan.objects.create(student=student, target_score=80)
        StudyPlanItem.objects.create(plan=plan, node=cls.demo_node)

        demo_version = AssignmentVersion.objects.create(
            assignment=cls.demo_assignment,
            number=1,
            statement=cls.demo_assignment.statement,
        )
        cls.demo_attempt = Attempt.objects.create(
            student=student,
            assignment=cls.demo_assignment,
            assignment_version=demo_version,
            submitted_answer="demo answer",
        )
        wbs_version = AssignmentVersion.objects.create(
            assignment=cls.wbs_assignment,
            number=1,
            statement=cls.wbs_assignment.statement,
        )
        cls.wbs_attempt = Attempt.objects.create(
            student=student,
            assignment=cls.wbs_assignment,
            assignment_version=wbs_version,
            submitted_answer="wbs answer",
        )

    def test_dry_run_reports_full_collector_graph_and_changes_nothing(self):
        original_counts = self._counts()
        dry_output = StringIO()
        call_command("purge_demo_content", "--dry-run", stdout=dry_output)

        self.assertEqual(self._counts(), original_counts)
        self.assertIn("knowledge.SkillMastery: 1", dry_output.getvalue())
        self.assertIn("content.AssignmentVersion: 1", dry_output.getvalue())
        self.assertIn("practice.Attempt: 1", dry_output.getvalue())
        self.assertIn("Ученики с активным планом, требующим пересборки: 1", dry_output.getvalue())

    def test_two_plan_items_report_one_distinct_student(self):
        plan = StudyPlan.objects.get(student=self.student, status=StudyPlan.Status.ACTIVE)
        StudyPlanItem.objects.create(plan=plan, node=self.demo_node, order=1)

        dry_output = StringIO()
        call_command("purge_demo_content", "--dry-run", stdout=dry_output)
        self.assertIn(
            "Ученики с активным планом, требующим пересборки: 1",
            dry_output.getvalue(),
        )

        delete_output = StringIO()
        call_command("purge_demo_content", "--yes", stdout=delete_output)
        self.assertIn(
            f"Нужно пересобрать планы учеников: 1 (id: {self.student.pk}).",
            delete_output.getvalue(),
        )

    def test_without_yes_refuses_and_changes_nothing(self):
        original_counts = self._counts()
        refused_output = StringIO()
        with self.assertRaisesRegex(CommandError, "--yes"):
            call_command("purge_demo_content", stdout=refused_output)
        self.assertEqual(self._counts(), original_counts)

    def test_yes_deletes_demo_attempt_and_preserves_wbs_attempt(self):
        delete_output = StringIO()
        call_command("purge_demo_content", "--yes", stdout=delete_output)
        self.assertFalse(Attempt.objects.filter(pk=self.demo_attempt.pk).exists())
        self.assertTrue(Attempt.objects.filter(pk=self.wbs_attempt.pk).exists())
        self.assertFalse(
            KnowledgeNode.objects.filter(code__in=("frac-powers", "vectors")).exists()
        )
        self.assertFalse(TopicCluster.objects.filter(title="Функции и графики").exists())
        self.assertFalse(Assignment.objects.filter(pk=self.demo_assignment.pk).exists())
        self.assertTrue(Assignment.objects.filter(pk=self.wbs_assignment.pk).exists())
        self.assertFalse(SkillMastery.objects.filter(node__code="frac-powers").exists())
        self.assertFalse(Promotion.objects.filter(code="START10").exists())
        self.assertIn("Нужно пересобрать планы учеников: 1", delete_output.getvalue())

    def test_shared_title_ege2027_cluster_and_node_are_kept(self):
        call_command("purge_demo_content", "--yes", stdout=StringIO())

        self.assertTrue(TopicCluster.objects.filter(title="Векторы").exists())
        self.assertTrue(
            KnowledgeNode.objects.filter(
                code__startswith="SK-MA-", cluster__title="Векторы"
            ).exists()
        )

    def test_second_run_is_idempotent(self):
        call_command("purge_demo_content", "--yes", stdout=StringIO())
        second_output = StringIO()
        call_command("purge_demo_content", "--yes", stdout=second_output)
        self.assertNotIn("content.Assignment:", second_output.getvalue())
        self.assertNotIn("knowledge.KnowledgeNode:", second_output.getvalue())

    def test_non_demo_protected_object_aborts_dry_run_and_delete(self):
        path = SolutionPath.objects.create(
            assignment=self.wbs_assignment,
            code="non-demo-protected-path",
            title="WBS path",
        )
        step = SolutionStep.objects.create(
            path=path,
            order=1,
            node=self.demo_node,
            description="Non-demo content using a demo node",
        )
        original_counts = self._counts()

        for arguments in (("--dry-run",), ("--yes",)):
            with self.subTest(arguments=arguments):
                with self.assertRaisesRegex(
                    CommandError, r"недемо-контенту.*content\.SolutionStep\(pk="
                ):
                    call_command("purge_demo_content", *arguments, stdout=StringIO())
                self.assertEqual(self._counts(), original_counts)
                self.assertTrue(SolutionStep.objects.filter(pk=step.pk).exists())

    @staticmethod
    def _counts():
        return {
            "nodes": KnowledgeNode.objects.count(),
            "clusters": TopicCluster.objects.count(),
            "assignments": Assignment.objects.count(),
            "masteries": SkillMastery.objects.count(),
            "promotions": Promotion.objects.count(),
            "theory": TheoryQuestion.objects.count(),
            "versions": AssignmentVersion.objects.count(),
            "attempts": Attempt.objects.count(),
        }
