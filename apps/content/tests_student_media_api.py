from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.knowledge.api import NodeDetailView
from apps.knowledge.tests import make_node, make_student
from apps.practice.api import DueReviewsView
from apps.practice.models import MistakeBacklogItem, ReviewSchedule

from .api import AssignmentSerializer, LessonSerializer
from .lesson_api import _stage_payload
from .models import Assignment, ConspectPage, DailyChallenge, Lesson, TheoryBlock
from .student_api import DailyChallengeView


PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00"


class StudentMediaApiTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls._media = TemporaryDirectory()
        cls._settings = override_settings(MEDIA_ROOT=cls._media.name)
        cls._settings.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._settings.disable()
        cls._media.cleanup()

    def setUp(self):
        self.student = make_student("student-media-api")
        self.node = make_node("student-media-node")
        self.lesson = Lesson.objects.create(
            node=self.node,
            title="Опубликованный урок",
            status=Lesson.Status.PUBLISHED,
            published_at=timezone.now(),
        )
        self.block = TheoryBlock.objects.create(
            lesson=self.lesson, title="Теория", body="Старый текст"
        )
        self.assignment = Assignment.objects.create(
            lesson=self.lesson,
            title="Задача с рисунком",
            statement="Найдите длину.",
            image_alt="Чертёж треугольника ABC",
            correct_answer="1",
        )
        self.assignment.image.save(
            "triangle.png", ContentFile(PNG_BYTES), save=True
        )

    def _conspect_page(self):
        page = ConspectPage(
            lesson=self.lesson,
            source_key="01",
            source_page=3,
            order=0,
        )
        page.image.save(
            "p003.webp", ContentFile(b"RIFF\x04\x00\x00\x00WEBP"), save=True
        )
        return page

    def _get(self, view, path, **kwargs):
        request = APIRequestFactory().get(path)
        force_authenticate(request, user=self.student.user)
        return view.as_view()(request, **kwargs)

    def test_assignment_serializer_includes_image_fields_for_shared_consumers(self):
        payload = AssignmentSerializer(self.assignment).data

        self.assertEqual(payload["image_url"], self.assignment.image.url)
        self.assertEqual(payload["image_alt"], "Чертёж треугольника ABC")

    def test_lesson_serializer_and_stage_payload_return_theory_and_pages(self):
        page = self._conspect_page()

        lesson_payload = LessonSerializer(self.lesson).data
        stage_payload = _stage_payload(self.student, self.node)

        self.assertEqual(len(lesson_payload["theory_blocks"]), 1)
        self.assertEqual(
            lesson_payload["conspect_pages"][0]["image_url"], page.image.url
        )
        self.assertEqual(len(stage_payload["theory_blocks"]), 1)
        self.assertEqual(
            stage_payload["conspect_pages"][0]["source_page"], 3
        )

    def test_draft_lesson_preview_keeps_its_theory_without_student_leak(self):
        draft = Lesson.objects.create(node=self.node, title="Черновик")
        draft_block = TheoryBlock.objects.create(
            lesson=draft, title="Черновая теория", body="Только методисту"
        )

        payload = LessonSerializer(draft).data

        self.assertEqual(payload["theory_blocks"][0]["id"], draft_block.id)
        self.assertEqual(payload["conspect_pages"], [])

    def test_daily_challenge_adds_image_fields_next_to_statement(self):
        DailyChallenge.objects.create(
            date=timezone.localdate(), assignment=self.assignment, is_active=True
        )

        response = self._get(DailyChallengeView, "/api/daily/")

        self.assertEqual(response.status_code, 200)
        challenge = response.data["challenge"]
        self.assertEqual(challenge["statement"], self.assignment.statement)
        self.assertEqual(challenge["image_url"], self.assignment.image.url)
        self.assertEqual(challenge["image_alt"], self.assignment.image_alt)

    def test_due_review_adds_image_fields_next_to_statement(self):
        backlog = MistakeBacklogItem.objects.create(
            student=self.student, assignment=self.assignment, node=self.node
        )
        review = ReviewSchedule.objects.create(
            backlog_item=backlog,
            interval_days=1,
            due_date=timezone.localdate(),
        )
        with patch(
            "apps.practice.services.daily_backlog",
            return_value={"today": [review]},
        ):
            response = self._get(DueReviewsView, "/api/reviews/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[0]["image_url"], self.assignment.image.url)
        self.assertEqual(response.data[0]["image_alt"], self.assignment.image_alt)

    def test_node_detail_returns_theory_and_conspect_pages(self):
        page = self._conspect_page()
        allowed = SimpleNamespace(allowed=True)
        with patch("apps.billing.access.feature_access", return_value=allowed):
            response = self._get(
                NodeDetailView, f"/api/nodes/{self.node.id}/", node_id=self.node.id
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["theory"]), 1)
        self.assertEqual(
            response.data["conspect_pages"][0]["image_url"], page.image.url
        )
