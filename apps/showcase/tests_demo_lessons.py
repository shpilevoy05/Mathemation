"""Бесплатные уроки демо-кабинета: разбор демоверсии ЕГЭ по номерам."""

import re
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.content.models import Assignment

from . import demo_lessons
from .demo_lessons import DEMO_LESSONS, DEMO_LESSONS_BY_NUMBER


class DemoLessonRegistryTests(TestCase):
    def test_part_one_and_the_part_two_numbers_from_the_video(self):
        self.assertEqual([lesson.number for lesson in DEMO_LESSONS], [*range(1, 13), 13, 15, 16])
        self.assertTrue(all(lesson.video_id for lesson in DEMO_LESSONS))

    def test_only_part_one_is_checkable(self):
        self.assertEqual(
            [lesson.number for lesson in DEMO_LESSONS if lesson.checkable], list(range(1, 13))
        )

    def test_answers_are_checkable_numbers(self):
        for lesson in DEMO_LESSONS:
            if not lesson.checkable:
                continue
            task = Assignment(correct_answer=lesson.answer, answer_type=Assignment.AnswerType.NUMBER)
            with self.subTest(number=lesson.number):
                self.assertIs(task.check_answer(lesson.answer), True)

    def test_figures_exist_and_have_descriptions(self):
        for lesson in DEMO_LESSONS:
            if not lesson.figure:
                continue
            with self.subTest(number=lesson.number):
                self.assertTrue((Path(settings.BASE_DIR) / "static" / lesson.figure).is_file())
                self.assertTrue(lesson.figure_alt.strip())

    def test_statements_use_balanced_latex(self):
        for lesson in DEMO_LESSONS:
            with self.subTest(number=lesson.number):
                self.assertEqual(lesson.statement.count("\\("), lesson.statement.count("\\)"))
                self.assertNotIn("$", lesson.statement)

    def test_every_formula_parses_in_vendored_katex(self):
        import json
        import shutil
        import subprocess
        from tempfile import TemporaryDirectory

        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        formula = re.compile(r"\\\((.*?)\\\)|\\\[(.*?)\\\]")
        items = [
            {"id": f"demo-{lesson.number}", "tex": match.group(1) or match.group(2)}
            for lesson in DEMO_LESSONS
            for match in formula.finditer(lesson.statement)
        ]
        self.assertGreater(len(items), 20)
        base = Path(settings.BASE_DIR)
        with TemporaryDirectory() as folder:
            data = Path(folder) / "formulas.json"
            data.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
            result = subprocess.run(
                [node, str(base / "apps/content/test_support/katex_render.cjs"),
                 str(base / "static/vendor/katex/katex.min.js"), str(data)],
                capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_demo_tasks_stay_out_of_the_bank(self):
        """Задачи живут в коде: в банке, планах и арене их нет."""
        self.assertFalse(Assignment.objects.filter(source_ref__startswith="DEMO").exists())


class DemoLessonPagesTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_list_links_every_lesson(self):
        response = self.client.get(reverse("demo_lessons"))

        self.assertEqual(response.status_code, 200)
        for lesson in DEMO_LESSONS:
            self.assertContains(response, reverse("demo_lesson", args=[lesson.number]))

    def test_lesson_page_has_video_task_and_locked_review(self):
        lesson = replace(DEMO_LESSONS_BY_NUMBER[11], video_id="video-11")
        with patch.dict(demo_lessons.DEMO_LESSONS_BY_NUMBER, {11: lesson}):
            response = self.client.get(reverse("demo_lesson", args=[11]))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(reverse("demo_lesson_playback", args=[11]), html)
        self.assertIn("ax^{2}+bx+c", html)
        self.assertIn("img/demo-exam/task11.png", html)
        self.assertIn(reverse("demo_lesson_check", args=[11]), html)
        self.assertIn("В бесплатной демо-версии отработки нет", html)
        self.assertIn(reverse("demo_lesson", args=[12]), html)

    def test_unknown_number_is_404(self):
        self.assertEqual(self.client.get("/demo/lessons/14/").status_code, 404)

    def test_part_two_lesson_has_no_answer_form(self):
        response = self.client.get(reverse("demo_lesson", args=[16]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "data-demo-lesson-form")
        self.assertContains(response, "эксперт проверяет")
        self.assertContains(response, "<br>")


class DemoLessonApiTests(TestCase):
    def setUp(self):
        cache.clear()

    def check(self, number, answer):
        return self.client.post(
            reverse("demo_lesson_check", args=[number]), {"answer": answer}, content_type="application/json"
        )

    def test_check_accepts_comma_or_point_and_rejects_wrong(self):
        self.assertIs(self.check(4, "0,35").data["correct"], True)
        self.assertIs(self.check(4, "0.35").data["correct"], True)
        self.assertIs(self.check(12, "-83").data["correct"], True)
        self.assertIs(self.check(12, "83").data["correct"], False)

    def test_check_does_not_record_anything(self):
        from apps.practice.models import Attempt

        self.check(1, "61")
        self.assertFalse(Attempt.objects.exists())

    def test_check_reveals_no_answer(self):
        body = self.check(3, "1").content.decode()
        self.assertNotIn("340", body)

    def test_check_unknown_number_is_404(self):
        self.assertEqual(self.check(14, "1").status_code, 404)

    def test_part_two_is_not_checked(self):
        self.assertEqual(self.check(13, "1").status_code, 404)

    def test_playback_without_uploaded_video_is_404(self):
        lesson = replace(DEMO_LESSONS_BY_NUMBER[1], video_id="")
        with patch.dict(demo_lessons.DEMO_LESSONS_BY_NUMBER, {1: lesson}):
            response = self.client.get(reverse("demo_lesson_playback", args=[1]))
        self.assertEqual(response.status_code, 404)

    @override_settings(KINESCOPE_SIGNING_KEY="")
    def test_playback_is_a_public_embed_without_signing_key(self):
        lesson = replace(DEMO_LESSONS_BY_NUMBER[1], video_id="abc")
        with patch.dict(demo_lessons.DEMO_LESSONS_BY_NUMBER, {1: lesson}):
            response = self.client.get(reverse("demo_lesson_playback", args=[1]))
        self.assertEqual(response.data["url"], "https://kinescope.io/embed/abc")
        self.assertTrue(response.data["can_embed"])

    @override_settings(KINESCOPE_SIGNING_KEY="secret-key-for-tests", KINESCOPE_KEY_ID="kid")
    def test_playback_is_signed_for_a_guest_when_key_is_set(self):
        lesson = replace(DEMO_LESSONS_BY_NUMBER[1], video_id="abc")
        with patch.dict(demo_lessons.DEMO_LESSONS_BY_NUMBER, {1: lesson}):
            response = self.client.get(reverse("demo_lesson_playback", args=[1]))
        self.assertTrue(response.data["is_private"])
        self.assertRegex(response.data["url"], r"^https://kinescope\.io/embed/abc\?token=")
        self.assertIsNone(re.search(r"sub", response.data["url"]))
