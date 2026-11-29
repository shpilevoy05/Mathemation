from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import User
from apps.content.models import Assignment
from apps.knowledge.models import KnowledgeNode, TopicCluster


PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00"


class AssignmentImageStudioTests(TestCase):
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
        self.methodist = User.objects.create_user(
            "image-methodist", role=User.Role.METHODIST
        )
        cluster = TopicCluster.objects.create(title="Геометрия")
        self.node = KnowledgeNode.objects.create(
            code="studio-image-node", title="Треугольники", cluster=cluster
        )
        self.client.force_login(self.methodist)

    def _data(self, **overrides):
        data = {
            "title": "Задача с чертежом",
            "lesson": "",
            "statement": "Найдите сторону.",
            "image_alt": "Треугольник с отмеченной стороной",
            "exam_part": "1",
            "difficulty": "2",
            "max_score": "1",
            "answer_type": Assignment.AnswerType.NUMBER,
            "correct_answer": "5",
            "answer_spec": "{}",
            "reference_solution": "Применим теорему.",
            "arena_enabled": "on",
            "change_note": "",
            "skills-TOTAL_FORMS": "1",
            "skills-INITIAL_FORMS": "0",
            "skills-MIN_NUM_FORMS": "0",
            "skills-MAX_NUM_FORMS": "1000",
            "skills-0-node": str(self.node.pk),
            "skills-0-weight": "1",
        }
        data.update(overrides)
        return data

    def test_studio_accepts_multipart_assignment_image(self):
        image = SimpleUploadedFile("triangle.png", PNG_BYTES, content_type="image/png")

        response = self.client.post(
            reverse("studio_task_new"), self._data(image=image)
        )

        assignment = Assignment.objects.get(title="Задача с чертежом")
        self.assertRedirects(
            response, reverse("studio_task_edit", args=[assignment.pk])
        )
        self.assertTrue(assignment.image.name.startswith("task_images/"))
        self.assertEqual(
            assignment.image_alt, "Треугольник с отмеченной стороной"
        )

    def test_studio_form_requires_alt_text_for_image(self):
        image = SimpleUploadedFile("triangle.png", PNG_BYTES, content_type="image/png")

        response = self.client.post(
            reverse("studio_task_new"), self._data(image=image, image_alt="")
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "Добавьте описание картинки для незрячих.",
            response.context["form"].errors["image_alt"],
        )
        self.assertFalse(Assignment.objects.exists())
