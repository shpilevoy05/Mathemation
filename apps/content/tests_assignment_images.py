from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from .models import ASSIGNMENT_IMAGE_MAX_BYTES, Assignment


PNG = b"\x89PNG\r\n\x1a\n" + b"png-data"


class AssignmentImageValidationTests(SimpleTestCase):
    def _assignment(self, name, content, *, alt="График функции"):
        return Assignment(
            title="Задача с рисунком",
            statement="Найдите значение.",
            image=SimpleUploadedFile(name, content),
            image_alt=alt,
        )

    def assert_image_error(self, assignment, field="image"):
        with self.assertRaises(ValidationError) as context:
            assignment.full_clean(validate_constraints=False)
        self.assertIn(field, context.exception.message_dict)

    def test_rejects_bad_extension(self):
        self.assert_image_error(self._assignment("figure.gif", PNG))

    def test_rejects_svg(self):
        self.assert_image_error(
            self._assignment("figure.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>')
        )

    def test_rejects_fake_magic_bytes(self):
        self.assert_image_error(self._assignment("figure.png", b"not-a-png"))

    def test_rejects_file_larger_than_two_megabytes(self):
        content = PNG + b"x" * (ASSIGNMENT_IMAGE_MAX_BYTES + 1)
        self.assert_image_error(self._assignment("figure.png", content))

    def test_requires_alt_text_when_image_is_set(self):
        self.assert_image_error(self._assignment("figure.png", PNG, alt=""), "image_alt")

    def test_accepts_png_jpeg_and_webp_signatures(self):
        cases = (
            ("figure.png", PNG),
            ("figure.jpg", b"\xff\xd8\xffjpeg-data"),
            ("figure.jpeg", b"\xff\xd8\xffjpeg-data"),
            ("figure.webp", b"RIFF\x04\x00\x00\x00WEBPdata"),
        )
        for name, content in cases:
            with self.subTest(name=name):
                self._assignment(name, content).full_clean(validate_constraints=False)

    def test_image_url_is_empty_without_image(self):
        self.assertEqual(Assignment().image_url, "")
