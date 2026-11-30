from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import StudentProfile, User
from apps.arena.models import ArenaProfile
from apps.content.models import Assignment, SolutionPath
from apps.content.wbs_assignments import ASSIGNMENTS as WBS_ASSIGNMENTS
from apps.content.wbs_task_bank import TASKS as WBS_TASKS
from apps.diagnostics.models import DiagnosticTest
from apps.events.models import Event
from apps.exams.models import ExamProfile, ExamTask, ExamTaskSkill
from apps.expert_review.models import ExpertReviewRequest
from apps.gamification.leagues import enable_leagues
from apps.gamification.models import LeagueMember
from apps.knowledge.models import SkillMastery
from apps.mocks.models import MockExam, MockExamResult
from apps.planning.models import StudyPlanItem, Trajectory
from apps.practice.models import Attempt, MistakeBacklogItem, ReviewSchedule
from apps.progress.services import ceiling_forecast, forecast_interval, students_at_risk
from apps.web.services import expert_queue_context

from .services import (
    SHOWCASE_WARM_PATHS,
    curated_try_tasks,
    showcase_cache_version,
    showcase_page_cache_key,
    warm_showcase_cache,
)


DEMO_PATHS = [
    "/demo/", "/demo/map/", "/demo/track/", "/demo/forecast/",
    "/demo/schedule/", "/demo/practice/", "/demo/daily/",
    "/demo/diagnostics/", "/demo/mocks/", "/demo/mocks/result/",
    "/demo/arena/", "/demo/leagues/", "/demo/shop/", "/demo/parent/",
]


class ShowcaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=StringIO())
        call_command("refresh_showcase", stdout=StringIO())

    def setUp(self):
        cache.clear()
        self.student = StudentProfile.objects.get(is_showcase=True)
        self.real_user = User.objects.get(username="student")

    def tearDown(self):
        cache.clear()

    def test_anonymous_root_is_landing_and_authenticated_root_is_dashboard(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "landing.html")
        self.assertEqual(response.context["demo_urls"]["student"], "/demo/")
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("max-age=600", response["Cache-Control"])
        self.assertEqual(cache.get(showcase_page_cache_key("/")), response.content)
        self.assertIn("Cookie", response.get("Vary", ""))

        self.client.force_login(self.real_user)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "dashboard.html")

    def test_cached_demo_body_has_per_visitor_csrf_cookie_and_no_cookie_headers(self):
        first_client = Client()
        first = first_client.get("/demo/")
        cached = cache.get(showcase_page_cache_key("/demo/"))

        self.assertIsInstance(cached, bytes)
        self.assertEqual(cached, first.content)
        self.assertNotIn(b"csrfmiddlewaretoken", cached)
        self.assertIn("private", first["Cache-Control"])
        self.assertIn("max-age=600", first["Cache-Control"])
        self.assertNotIn("Cookie", first.get("Vary", ""))

        second_client = Client()
        with patch(
            "apps.showcase.views.web_services.dashboard_context",
            side_effect=AssertionError("cached response rendered again"),
        ):
            second = second_client.get("/demo/")

        self.assertEqual(second.content, first.content)
        self.assertNotEqual(
            first_client.cookies["csrftoken"].value,
            second_client.cookies["csrftoken"].value,
        )
        self.assertIn("csrftoken", second.cookies)
        self.assertNotIn("Cookie", second.get("Vary", ""))

    def test_demo_render_is_shared_for_anonymous_and_logged_in_visitors(self):
        anonymous = Client().get("/demo/")
        logged_in = Client()
        logged_in.force_login(self.real_user)

        response = logged_in.get("/demo/")

        self.assertEqual(response.content, anonymous.content)
        self.assertContains(response, "Аня")

    def test_refresh_bumps_version_and_warms_every_showcase_path(self):
        old_version = showcase_cache_version()
        stdout = StringIO()

        call_command("refresh_showcase", stdout=stdout)

        new_version = showcase_cache_version()
        self.assertNotEqual(new_version, old_version)
        for path in SHOWCASE_WARM_PATHS:
            with self.subTest(path=path):
                self.assertIsNotNone(cache.get(showcase_page_cache_key(path)))
        self.assertIn(
            f"Showcase cache warmed: {len(SHOWCASE_WARM_PATHS)} pages in ",
            stdout.getvalue(),
        )

    @override_settings(ALLOWED_HOSTS=["matemacia.ru"], PUBLIC_SITE_URL="")
    def test_warming_uses_first_concrete_allowed_host(self):
        page_count, _elapsed = warm_showcase_cache()

        self.assertEqual(page_count, len(SHOWCASE_WARM_PATHS))
        cached_landing = cache.get(showcase_page_cache_key("/"))
        self.assertIn(b"http://matemacia.ru/", cached_landing)

    def test_every_demo_page_is_public_get_only_and_has_demo_context(self):
        for path in DEMO_PATHS:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["demo"]["active"])
                self.assertEqual(self.client.post(path, {}).status_code, 405)
        cache.clear()
        self.assertIsNotNone(self.client.get("/demo/daily/").context["challenge"])

    def test_every_demo_page_is_200_while_data_is_missing(self):
        self.student.user.delete()
        cache.clear()
        for path in DEMO_PATHS:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Демонстрационный кабинет готовится")

    def test_check_uses_real_checker_without_writes_or_answer_leak(self):
        assignment = curated_try_tasks(self.student).first()
        client = Client(enforce_csrf_checks=True)
        client.get("/demo/")
        token = client.cookies["csrftoken"].value
        before = (Attempt.objects.count(), Event.objects.count())

        correct = client.post(
            reverse("demo_check"),
            {"assignment": assignment.pk, "answer": assignment.correct_answer},
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )
        wrong = client.post(
            reverse("demo_check"),
            {"assignment": assignment.pk, "answer": "__неверно__"},
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )
        unknown = client.post(
            reverse("demo_check"),
            {"assignment": 999999, "answer": "1"},
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )

        self.assertEqual(correct.status_code, 200)
        self.assertTrue(correct.json()["correct"])
        self.assertFalse(wrong.json()["correct"])
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual((Attempt.objects.count(), Event.objects.count()), before)
        self.assertNotIn("answer", correct.json())
        self.assertNotIn(assignment.correct_answer, correct.content.decode("utf-8"))
        self.assertEqual(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["demo_check"], "20/min")

    def test_check_requires_csrf(self):
        assignment = curated_try_tasks(self.student).first()
        client = Client(enforce_csrf_checks=True)
        response = client.post(
            reverse("demo_check"),
            {"assignment": assignment.pk, "answer": "1"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_refresh_is_idempotent_and_builds_promised_picture(self):
        before = self._showcase_counts()
        call_command("refresh_showcase", stdout=StringIO())
        after = self._showcase_counts()
        student = StudentProfile.objects.get(is_showcase=True)

        self.assertEqual(after, before)
        self.assertEqual(student.gamification_profile.streak_current, 12)
        self.assertEqual(MockExamResult.objects.filter(student=student).count(), 1)
        self.assertTrue(StudyPlanItem.objects.filter(
            plan__student=student, due_date=timezone.localdate()
        ).exists())
        membership = LeagueMember.objects.get(student=student)
        self.assertFalse(membership.cohort.members.filter(
            student__is_showcase=False
        ).exists())
        self.assertFalse(student.user.has_usable_password())

    def test_showcase_learning_history_matches_sales_demo_contract(self):
        student = self.student
        attempts = Attempt.objects.filter(student=student)
        diagnostic = attempts.filter(context=Attempt.Context.DIAGNOSTIC)
        today = timezone.localdate()

        self.assertGreaterEqual(attempts.count(), 170)
        self.assertLessEqual(attempts.count(), 220)
        self.assertEqual(diagnostic.count(), 38)
        self.assertEqual(diagnostic.filter(is_correct=True).count(), 25)
        self.assertGreaterEqual(forecast_interval(student)["scaled"], 68)
        self.assertLessEqual(forecast_interval(student)["scaled"], 74)
        ceiling = ceiling_forecast(student)
        self.assertGreaterEqual(ceiling["ceiling_score"], 80, ceiling)
        self.assertGreaterEqual(SkillMastery.objects.filter(
            student=student, status=SkillMastery.Status.MASTERED
        ).count(), 3)
        self.assertGreater(SkillMastery.objects.filter(
            student=student,
            status__in=(
                SkillMastery.Status.IN_PROGRESS,
                SkillMastery.Status.PRACTICED,
            ),
        ).count(), 10)
        self.assertEqual(SkillMastery.objects.filter(
            student=student, status=SkillMastery.Status.DECAYED
        ).count(), 2)
        self.assertGreaterEqual(MistakeBacklogItem.objects.filter(student=student).count(), 5)
        self.assertTrue(ReviewSchedule.objects.filter(
            backlog_item__student=student,
            due_date=today,
            status=ReviewSchedule.Status.PENDING,
        ).exists())

        today_items = StudyPlanItem.objects.filter(
            plan__student=student, due_date=today
        )
        self.assertGreaterEqual(today_items.count(), 3)
        self.assertLessEqual(today_items.count(), 5)
        self.assertTrue(today_items.filter(status=StudyPlanItem.Status.DONE).exists())

        mock = MockExamResult.objects.get(student=student)
        self.assertEqual(mock.status, MockExamResult.Status.COMPLETED)
        self.assertGreater(mock.primary_score, mock.exam.assignments.filter(exam_part=1).count() / 2)
        reviews = ExpertReviewRequest.objects.filter(student=student, mock_result=mock)
        if mock.exam.assignments.filter(exam_part=2).exists():
            self.assertGreater(mock.part2_primary_score, 0)
            self.assertTrue(reviews.filter(score_by_criteria__isnull=False).exists())
        else:
            self.assertEqual(mock.part2_primary_score, 0)
            self.assertFalse(reviews.exists())
            self.assertContains(
                self.client.get("/demo/mocks/result/"),
                "Решения части 2 не отправлялись",
            )

    def test_showcase_is_excluded_from_risks_expert_queue_friends_and_real_league(self):
        methodist = User.objects.get(username="methodist")
        with patch("apps.progress.services.plan_contract", return_value={
            "is_at_risk": True, "target_score": 80, "forecast_score": 50,
        }):
            self.assertNotIn(
                self.student,
                [row["student"] for row in students_at_risk(methodist)],
            )

        assignment = Assignment.objects.filter(exam_part=2).first() or Assignment.objects.first()
        ExpertReviewRequest.objects.create(
            student=self.student,
            assignment=assignment,
            solution_file="showcase/placeholder.pdf",
        )
        expert = User.objects.get(username="expert")
        self.assertFalse(any(
            row.student_id == self.student.pk
            for row in expert_queue_context(expert)["pending_reviews"]
        ))

        self.client.force_login(self.real_user)
        response = self.client.post(
            "/api/arena/friends/request/", {"username": self.student.user.username},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)

        real_member = enable_leagues(self.real_user.student_profile)
        showcase_member = LeagueMember.objects.get(student=self.student)
        self.assertNotEqual(real_member.cohort_id, showcase_member.cohort_id)

    def test_real_user_cannot_complete_showcase_plan_item(self):
        item = StudyPlanItem.objects.filter(plan__student=self.student).first()
        original_status = item.status
        self.client.force_login(self.real_user)
        response = self.client.post(f"/api/plan/items/{item.pk}/complete/")
        self.assertEqual(response.status_code, 404)
        item.refresh_from_db()
        self.assertEqual(item.status, original_status)

    def test_demo_pages_never_call_ai_provider(self):
        with patch("apps.ai_mentor.providers.get_provider") as provider:
            for path in DEMO_PATHS:
                self.assertEqual(self.client.get(path).status_code, 200)
        provider.assert_not_called()

    @staticmethod
    def _showcase_counts():
        student = StudentProfile.objects.get(is_showcase=True)
        return {
            "students": StudentProfile.objects.filter(is_showcase=True).count(),
            "attempts": Attempt.objects.filter(student=student).count(),
            "events": Event.objects.filter(student=student).count(),
            "items": StudyPlanItem.objects.filter(plan__student=student).count(),
            "mocks": MockExamResult.objects.filter(student=student).count(),
            "arena_profiles": ArenaProfile.objects.filter(student=student).count(),
            "league_members": LeagueMember.objects.filter(student=student).count(),
        }


class ShowcaseSharedContentIsolationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=StringIO())

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_refresh_twice_preserves_shared_content_and_hides_showcase_mock(self):
        before = self._shared_snapshot()

        call_command("refresh_showcase", stdout=StringIO())
        self.assertEqual(self._shared_snapshot(), before)
        call_command("refresh_showcase", stdout=StringIO())
        self.assertEqual(self._shared_snapshot(), before)

        exam = MockExam.objects.get(is_showcase=True)
        self.assertEqual(exam.title, "[Витрина] Пробник")
        self.assertFalse(exam.is_active)
        reviewer = User.objects.get(username="showcase-expert")
        self.assertEqual(reviewer.role, User.Role.EXPERT)
        self.assertFalse(reviewer.is_active)
        self.assertFalse(reviewer.has_usable_password())

        real_user = User.objects.get(username="student")
        self.client.force_login(real_user)
        response = self.client.get(reverse("mocks"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, exam.title)

        decoy_exam = MockExam.objects.create(title="Обычный новый пробник")
        MockExamResult.objects.create(
            student=StudentProfile.objects.get(is_showcase=True),
            exam=decoy_exam,
            status=MockExamResult.Status.COMPLETED,
            completed_at=timezone.now(),
        )
        self.client.logout()
        response = self.client.get("/demo/mocks/result/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, exam.title)
        self.assertNotContains(response, decoy_exam.title)

        methodist = User.objects.get(username="methodist")
        methodist.is_superuser = True
        methodist.save(update_fields=["is_superuser"])
        self.client.force_login(methodist)
        studio_response = self.client.get(reverse("studio_tests"))
        self.assertEqual(studio_response.status_code, 200)
        self.assertNotContains(studio_response, exam.title)
        admin_exams = self.client.get(reverse("admin:mocks_mockexam_changelist"))
        self.assertEqual(admin_exams.status_code, 200)
        self.assertNotContains(admin_exams, exam.title)
        admin_results = self.client.get(
            reverse("admin:mocks_mockexamresult_changelist")
        )
        self.assertEqual(admin_results.status_code, 200)
        self.assertFalse(
            admin_results.context["cl"].queryset.filter(exam=exam).exists()
        )

    def test_refresh_keeps_data_when_cache_warming_fails(self):
        stderr = StringIO()

        with patch(
            "apps.showcase.management.commands.refresh_showcase.rebuild_showcase_cache",
            side_effect=RuntimeError("cache unavailable"),
        ):
            with self.assertRaisesMessage(
                CommandError,
                "Данные витрины обновлены, но прогреть кеш не удалось",
            ):
                call_command(
                    "refresh_showcase", stdout=StringIO(), stderr=stderr
                )

        student = StudentProfile.objects.get(is_showcase=True)
        self.assertTrue(Attempt.objects.filter(student=student).exists())
        self.assertIn(
            "Данные витрины обновлены, но прогреть кеш не удалось",
            stderr.getvalue(),
        )

    def test_refresh_falls_back_to_assignment_tags_when_profile_tasks_have_no_skills(self):
        profile = ExamProfile.objects.get(is_active=True)
        part1_tasks = profile.tasks.filter(exam_part=ExamTask.Part.PART1)
        self.assertTrue(part1_tasks.exists())
        ExamTaskSkill.objects.filter(task__in=part1_tasks).delete()
        self.assertFalse(part1_tasks.filter(skills__isnull=False).exists())

        wbs_refs = {
            item["wbs_id"] for item in (*WBS_ASSIGNMENTS, *WBS_TASKS)
        }
        wbs_assignments = (
            Assignment.objects.filter(
                exam_part=Assignment.Part.PART1,
                source_ref__in=wbs_refs,
                skill_tags__isnull=False,
            )
            .exclude(correct_answer="")
            .distinct()
        )
        self.assertGreaterEqual(wbs_assignments.count(), 8)
        tagged_node_ids = set(
            wbs_assignments.values_list("skill_tags__node_id", flat=True)
        )

        call_command("refresh_showcase", stdout=StringIO())

        student = StudentProfile.objects.get(is_showcase=True)
        mastery_node_ids = set(
            SkillMastery.objects.filter(student=student).values_list(
                "node_id", flat=True
            )
        )
        self.assertTrue(mastery_node_ids)
        self.assertTrue(mastery_node_ids.issubset(tagged_node_ids))

    def test_refresh_cleans_only_exact_legacy_markers(self):
        assignment = Assignment.objects.create(
            source_ref="SHOWCASE-EGE-19",
            title="legacy",
            statement="legacy",
            exam_part=Assignment.Part.PART2,
        )
        SolutionPath.objects.create(
            assignment=assignment,
            code="showcase-reviewed-solution",
            title="legacy",
        )
        MockExam.objects.create(title="Демонстрационный пробник 2027")
        Trajectory.objects.create(
            slug="showcase-80",
            title="legacy",
            target_min=78,
            target_max=84,
        )
        untouched = Assignment.objects.create(
            source_ref="SHOWCASE-OTHER",
            title="untouched",
            statement="untouched",
        )
        stdout = StringIO()

        call_command("refresh_showcase", stdout=stdout)

        self.assertFalse(Assignment.objects.filter(source_ref="SHOWCASE-EGE-19").exists())
        self.assertFalse(SolutionPath.objects.filter(code="showcase-reviewed-solution").exists())
        self.assertFalse(MockExam.objects.filter(title="Демонстрационный пробник 2027").exists())
        self.assertFalse(Trajectory.objects.filter(slug="showcase-80").exists())
        self.assertTrue(Assignment.objects.filter(pk=untouched.pk).exists())
        self.assertIn(
            "Showcase cleanup: assignments=1, solution_paths=1, "
            "mock_exams=1, trajectories=1",
            stdout.getvalue(),
        )

    @staticmethod
    def _shared_snapshot():
        real_experts = User.objects.filter(role=User.Role.EXPERT).exclude(
            username="showcase-expert"
        )
        return {
            "assignments": (
                Assignment.objects.count(),
                tuple(Assignment.objects.order_by("pk").values_list("pk", flat=True)),
            ),
            "diagnostics": tuple(
                (
                    test.pk,
                    tuple(test.assignments.order_by("pk").values_list("pk", flat=True)),
                )
                for test in DiagnosticTest.objects.order_by("pk")
            ),
            "solution_paths": SolutionPath.objects.count(),
            "trajectories": Trajectory.objects.count(),
            "active_mocks": tuple(
                MockExam.objects.filter(is_active=True).order_by("pk").values_list(
                    "pk", flat=True
                )
            ),
            "expert_reviews": tuple(
                (expert.pk, expert.reviews_done.count())
                for expert in real_experts.order_by("pk")
            ),
        }


class ShowcaseFitsPostgresLimitsTests(TestCase):
    """SQLite не проверяет диапазон целых, а PostgreSQL проверяет.

    Демо-данные с номером когорты 65000 проходили тесты и падали на первой
    выкладке с «smallint out of range». Здесь каждое малое целое поле
    проверяется на диапазон PostgreSQL после сборки витрины.
    """

    SMALLINT_MAX = 32767

    def test_small_integer_values_fit_postgres_smallint(self):
        from django.apps import apps
        from django.db import models
        from django.db.models import Max, Min

        call_command("seed_demo", stdout=StringIO())
        call_command("refresh_showcase", stdout=StringIO())
        small = (models.SmallIntegerField, models.PositiveSmallIntegerField)
        for model in apps.get_models():
            for field in model._meta.concrete_fields:
                if not isinstance(field, small):
                    continue
                with self.subTest(field=f"{model._meta.label}.{field.name}"):
                    bounds = model.objects.aggregate(low=Min(field.name), high=Max(field.name))
                    if bounds["high"] is not None:
                        self.assertLessEqual(bounds["high"], self.SMALLINT_MAX)
                        self.assertGreaterEqual(bounds["low"], -self.SMALLINT_MAX - 1)
