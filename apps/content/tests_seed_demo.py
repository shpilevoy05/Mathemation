from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import ParentProfile, User
from apps.billing.models import Promotion
from apps.content.models import Assignment, Lesson, TheoryBlock, TheoryQuestion
from apps.diagnostics.models import DiagnosticTest
from apps.expert_review.models import ExpertReviewRequest
from apps.gamification.models import WeeklyQuest
from apps.knowledge.models import KnowledgeNode
from apps.mocks.models import MockExam
from apps.planning.models import StudyPlan
from apps.practice.models import Attempt


DEMO_NODE_CODES = {
    "frac-powers", "roots-logs", "trig-values", "linear-quadratic",
    "exp-log-eq", "trig-eq", "log-ineq", "triangles", "circles",
    "polyhedra", "plane-angles", "classic-prob", "compound-prob",
    "random-variables", "deriv-graph", "extrema", "parameter", "vectors",
    "applied-formulas", "graph-formula", "word-problems", "personal-finance",
    "economics", "number-theory",
}


class SeedDemoCommandTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=StringIO())

    def test_loads_only_methodist_content_and_test_accounts(self):
        self.assertEqual(KnowledgeNode.objects.count(), 288)
        self.assertEqual(Assignment.objects.count(), 528)
        self.assertEqual(Assignment.objects.exclude(source_ref="").count(), 528)
        self.assertFalse(KnowledgeNode.objects.filter(code__in=DEMO_NODE_CODES).exists())

        expected_roles = {
            "student": User.Role.STUDENT,
            "parent": User.Role.PARENT,
            "expert": User.Role.EXPERT,
            "methodist": User.Role.METHODIST,
            "smm": User.Role.SMM,
        }
        self.assertEqual(
            dict(User.objects.values_list("username", "role")), expected_roles
        )
        for user in User.objects.all():
            self.assertTrue(user.check_password("demo12345"), user.username)
        parent = ParentProfile.objects.get(user__username="parent")
        self.assertTrue(parent.children.filter(user__username="student").exists())
        self.assertTrue(StudyPlan.objects.filter(student__user__username="student").exists())
        self.assertTrue(WeeklyQuest.objects.filter(student__user__username="student").exists())

        self.assertFalse(Promotion.objects.filter(code__iexact="START10").exists())
        self.assertFalse(TheoryQuestion.objects.exists())
        self.assertEqual(Lesson.objects.filter(status=Lesson.Status.PUBLISHED).count(), 15)
        self.assertEqual(TheoryBlock.objects.count(), 15)
        self.assertEqual(
            DiagnosticTest.objects.get(title="Входная диагностика").assignments.count(),
            38,
        )
        self.assertFalse(MockExam.objects.exists())
        self.assertFalse(Attempt.objects.exists())
        self.assertFalse(ExpertReviewRequest.objects.exists())

    def test_second_run_is_idempotent(self):
        before = self._counts()

        call_command("seed_demo", stdout=StringIO())

        self.assertEqual(self._counts(), before)

    def test_key_student_pages_open_without_optional_content(self):
        self.client.force_login(User.objects.get(username="student"))
        for name in (
            "dashboard", "knowledge_map", "track", "practice_backlog",
            "mocks", "shop",
        ):
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    @staticmethod
    def _counts():
        return {
            "nodes": KnowledgeNode.objects.count(),
            "assignments": Assignment.objects.count(),
            "users": User.objects.count(),
            "plans": StudyPlan.objects.count(),
            "quests": WeeklyQuest.objects.count(),
        }
