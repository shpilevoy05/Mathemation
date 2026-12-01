from tempfile import TemporaryDirectory

from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from .models import Assignment
from .services import current_version, publish_assignment_version


PNG = b"\x89PNG\r\n\x1a\n" + b"versioned-image"


class AssignmentImageVersionTests(TestCase):
    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        self.settings_override = override_settings(MEDIA_ROOT=self.media.name)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)

    def test_image_and_alt_are_preserved_in_assignment_versions(self):
        assignment = Assignment.objects.create(
            title="Задача с рисунком",
            statement="Первое условие",
            image_alt="Первый чертёж",
        )
        assignment.image.save("first.png", ContentFile(PNG), save=True)

        first = current_version(assignment)
        second = publish_assignment_version(
            assignment,
            image=SimpleUploadedFile("second.png", PNG),
            image_alt="Исправленный чертёж",
            change_note="Заменён рисунок",
        )
        assignment.refresh_from_db()
        first.refresh_from_db()

        self.assertEqual(first.image.name, "task_images/first.png")
        self.assertEqual(first.image_alt, "Первый чертёж")
        self.assertNotEqual(second.image.name, first.image.name)
        self.assertEqual(second.image.name, assignment.image.name)
        self.assertEqual(second.image_alt, "Исправленный чертёж")
        self.assertTrue(first.image.storage.exists(first.image.name))
        self.assertTrue(second.image.storage.exists(second.image.name))
