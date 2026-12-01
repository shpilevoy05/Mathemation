import re
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.knowledge.markup.ege2027 import SKILLS
from apps.knowledge.markup_loader import load_markup
from apps.knowledge.models import KnowledgeNode

from .models import Assignment, AssignmentSkillTag, Lesson, TheoryBlock
from .part1_lessons import loader
from .part1_lessons.kinescope_manifest import read_manifest, write_manifest
from .part1_lessons.loader import BLOCK_TITLE, SPECS_BY_TASK


class KinescopeManifestTests(TestCase):
    def test_manifest_round_trip_is_sorted_utf8_and_atomic(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kinescope_videos.json"

            write_manifest({"я/видео.mp4": "id-2", "a/video.mp4": "id-1"}, path)

            self.assertEqual(
                read_manifest(path),
                {"a/video.mp4": "id-1", "я/видео.mp4": "id-2"},
            )
            text = path.read_text(encoding="utf-8")
            self.assertLess(text.index('"a/video.mp4"'), text.index('"я/видео.mp4"'))
            self.assertIn("я/видео.mp4", text)
            self.assertEqual(list(path.parent.glob("*.tmp")), [])


class Part1LessonLoaderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        load_markup("ege2027")

    def setUp(self):
        manifest_patch = patch.object(loader, "read_manifest", return_value={})
        manifest_patch.start()
        self.addCleanup(manifest_patch.stop)

    def _assert_validation_before_write(self, registry):
        with patch.object(loader, "SPECS_BY_TASK", registry):
            with self.assertRaises(ValidationError):
                loader.load_part1_lessons()
        self.assertFalse(Lesson.objects.exists())
        self.assertFalse(TheoryBlock.objects.exists())

    def _add_visible_assignment(self, spec):
        assignment = Assignment.objects.create(
            title=f"Задача для {spec.node_code}",
            statement="Условие",
            correct_answer="1",
            exam_part=Assignment.Part.PART1,
        )
        AssignmentSkillTag.objects.create(
            assignment=assignment,
            node=KnowledgeNode.objects.get(code=spec.node_code),
        )
        return assignment

    def test_validation_errors_happen_before_the_first_write(self):
        base = SPECS_BY_TASK[4][0]
        group = KnowledgeNode.objects.filter(
            node_type=KnowledgeNode.NodeType.GROUP
        ).first()
        self.assertIsNotNone(group)

        cases = (
            {4: (replace(base, node_code="SK-MA-NOT-FOUND"),)},
            {4: (replace(base, node_code=group.code),)},
            {12: (replace(base, task_number=12),)},
            {4: (base, base)},
            {4: (replace(base, body="  "),)},
        )
        for registry in cases:
            with self.subTest(registry=registry):
                self._assert_validation_before_write(registry)

    def test_registry_conflicts_are_validated_even_for_one_selected_task(self):
        task4 = SPECS_BY_TASK[4][0]
        duplicate_for_task5 = replace(task4, task_number=5)
        registries = (
            {4: (replace(task4, task_number=5),)},
            {4: (task4,), 5: (duplicate_for_task5,)},
        )

        for registry in registries:
            with self.subTest(registry=registry):
                with patch.object(loader, "SPECS_BY_TASK", registry):
                    with self.assertRaises(ValidationError):
                        loader.load_part1_lessons([4])
                self.assertFalse(Lesson.objects.exists())
                self.assertFalse(TheoryBlock.objects.exists())

    def test_one_part1_lesson_per_node_is_validated_before_write(self):
        task4 = SPECS_BY_TASK[4][0]
        second_title = replace(task4, title="Другой урок на том же узле")

        with patch.object(loader, "SPECS_BY_TASK", {4: (task4, second_title)}):
            with self.assertRaisesMessage(ValidationError, task4.node_code):
                loader.load_part1_lessons([4])

        self.assertFalse(Lesson.objects.exists())
        self.assertFalse(TheoryBlock.objects.exists())

    def test_part1_node_cannot_overlap_task12_lesson_spec(self):
        base = SPECS_BY_TASK[4][0]
        conflict_code = next(iter(loader._TASK12_NODE_CODES))
        registry = {4: (replace(base, node_code=conflict_code),)}

        with patch.object(loader, "SPECS_BY_TASK", registry):
            with self.assertRaisesMessage(ValidationError, conflict_code):
                loader.load_part1_lessons([4])

        self.assertFalse(Lesson.objects.exists())
        self.assertFalse(TheoryBlock.objects.exists())

    def test_removes_only_untouched_obsolete_draft(self):
        node_code, title, old_body = loader._OBSOLETE_DRAFTS_BY_TASK[5][0]
        lesson = Lesson.objects.create(
            node=KnowledgeNode.objects.get(code=node_code),
            title=title,
            order=5,
            status=Lesson.Status.DRAFT,
        )
        TheoryBlock.objects.create(
            lesson=lesson, title=BLOCK_TITLE, body=old_body, order=0
        )

        report = loader.load_part1_lessons([5])

        self.assertFalse(Lesson.objects.filter(pk=lesson.pk).exists())
        self.assertEqual(report.by_task[5].removed_obsolete_drafts, 1)
        self.assertEqual(report.by_task[5].preserved_obsolete_lessons, 0)

    def test_preserves_and_reports_all_obsolete_non_draft_lessons(self):
        node_code, title, old_body = loader._OBSOLETE_DRAFTS_BY_TASK[5][0]
        node = KnowledgeNode.objects.get(code=node_code)
        lessons = []
        for status in (Lesson.Status.PUBLISHED, Lesson.Status.ARCHIVED):
            lesson = Lesson.objects.create(
                node=node,
                title=title,
                order=5,
                status=status,
            )
            TheoryBlock.objects.create(
                lesson=lesson, title=BLOCK_TITLE, body=old_body, order=0
            )
            lessons.append(lesson)

        report = loader.load_part1_lessons([5])

        self.assertEqual(
            Lesson.objects.filter(pk__in=[lesson.pk for lesson in lessons]).count(),
            2,
        )
        self.assertEqual(report.by_task[5].removed_obsolete_drafts, 0)
        self.assertEqual(report.by_task[5].preserved_obsolete_lessons, 2)

    def test_creates_draft_lessons_with_one_owned_block_and_is_idempotent(self):
        expected = sum(len(specs) for specs in SPECS_BY_TASK.values())

        first = loader.load_part1_lessons()

        self.assertEqual(first.created, expected)
        self.assertEqual(first.updated, 0)
        self.assertEqual(first.unchanged, 0)
        self.assertEqual(Lesson.objects.count(), expected)
        self.assertFalse(Lesson.objects.exclude(status=Lesson.Status.DRAFT).exists())
        self.assertEqual(TheoryBlock.objects.filter(title=BLOCK_TITLE).count(), expected)
        for lesson in Lesson.objects.all():
            self.assertEqual(lesson.theory_blocks.filter(title=BLOCK_TITLE).count(), 1)

        second = loader.load_part1_lessons()

        self.assertEqual(second.created, 0)
        self.assertEqual(second.updated, 0)
        self.assertEqual(second.unchanged, expected)
        self.assertEqual(Lesson.objects.count(), expected)
        self.assertEqual(TheoryBlock.objects.filter(title=BLOCK_TITLE).count(), expected)

    def test_published_lesson_is_not_overwritten_and_is_reported(self):
        loader.load_part1_lessons()
        spec = SPECS_BY_TASK[4][0]
        lesson = Lesson.objects.get(node__code=spec.node_code, title=spec.title)
        block = lesson.theory_blocks.get(title=BLOCK_TITLE)
        block.body = "Редакция методиста"
        block.save(update_fields=["body"])
        lesson.status = Lesson.Status.PUBLISHED
        lesson.save(update_fields=["status"])

        report = loader.load_part1_lessons([4])

        block.refresh_from_db()
        self.assertEqual(block.body, "Редакция методиста")
        self.assertEqual(report.by_task[4].skipped_published, 1)

    def test_draft_primary_video_is_kept_in_sync_with_manifest(self):
        spec = next(
            spec
            for spec in SPECS_BY_TASK[10]
            if spec.video_files
            and spec.video_files[0] == "Задание 10/итог/арифмет.mp4"
        )
        with patch.object(
            loader, "read_manifest", return_value={spec.video_files[0]: "video-10"}
        ):
            first = loader.load_part1_lessons([10])

        lesson = Lesson.objects.get(node__code=spec.node_code, title=spec.title)
        self.assertEqual(lesson.video_provider, Lesson.VideoProvider.KINESCOPE)
        self.assertEqual(lesson.video_url, "video-10")
        self.assertEqual(first.videos_assigned, 1)

        lesson.video_provider = Lesson.VideoProvider.OTHER
        lesson.video_url = "https://example.com/editorial-video"
        lesson.save(update_fields=["video_provider", "video_url"])
        with patch.object(
            loader, "read_manifest", return_value={spec.video_files[0]: "video-new"}
        ):
            second = loader.load_part1_lessons([10])

        lesson.refresh_from_db()
        self.assertEqual(lesson.video_provider, Lesson.VideoProvider.KINESCOPE)
        self.assertEqual(lesson.video_url, "video-new")
        self.assertEqual(second.videos_assigned, 1)
        self.assertIn("видео проставлено 1", second.lines()[0])

    def test_published_and_archived_empty_videos_get_manifest_ids(self):
        specs = [
            spec
            for spec in SPECS_BY_TASK[10]
            if spec.video_files
            and spec.video_files[0]
            in {
                "Задание 10/итог/арифмет.mp4",
                "Задание 10/итог/смеси и сплавы.mp4",
            }
        ]
        with patch.object(loader, "read_manifest", return_value={}):
            loader.load_part1_lessons([10])
        lessons = [
            Lesson.objects.get(node__code=spec.node_code, title=spec.title)
            for spec in specs
        ]
        for lesson, status in zip(
            lessons, (Lesson.Status.PUBLISHED, Lesson.Status.ARCHIVED)
        ):
            lesson.status = status
            lesson.video_provider = Lesson.VideoProvider.OTHER
            lesson.save(update_fields=["status", "video_provider"])
        manifest = {spec.video_files[0]: f"video-{index}" for index, spec in enumerate(specs)}

        with patch.object(loader, "read_manifest", return_value=manifest):
            report = loader.load_part1_lessons([10])

        for index, lesson in enumerate(lessons):
            lesson.refresh_from_db()
            self.assertEqual(lesson.video_provider, Lesson.VideoProvider.KINESCOPE)
            self.assertEqual(lesson.video_url, f"video-{index}")
        self.assertEqual(report.videos_assigned, 2)

    def test_published_existing_video_is_not_overwritten_by_manifest(self):
        spec = next(
            spec
            for spec in SPECS_BY_TASK[10]
            if spec.video_files
            and spec.video_files[0] == "Задание 10/итог/арифмет.mp4"
        )
        with patch.object(loader, "read_manifest", return_value={}):
            loader.load_part1_lessons([10])
        lesson = Lesson.objects.get(node__code=spec.node_code, title=spec.title)
        lesson.status = Lesson.Status.PUBLISHED
        lesson.video_provider = Lesson.VideoProvider.RUTUBE
        lesson.video_url = "https://rutube.ru/video/editorial/"
        lesson.save(update_fields=["status", "video_provider", "video_url"])

        with patch.object(
            loader, "read_manifest", return_value={spec.video_files[0]: "video-new"}
        ):
            report = loader.load_part1_lessons([10])

        lesson.refresh_from_db()
        self.assertEqual(lesson.video_provider, Lesson.VideoProvider.RUTUBE)
        self.assertEqual(lesson.video_url, "https://rutube.ru/video/editorial/")
        self.assertEqual(report.videos_assigned, 0)

    def test_command_dry_run_writes_nothing(self):
        output = StringIO()

        call_command(
            "load_part1_lessons", "--task", "4", "--dry-run", stdout=output
        )

        self.assertIn("Сухой прогон: изменения не сохранены", output.getvalue())
        self.assertFalse(Lesson.objects.exists())
        self.assertFalse(TheoryBlock.objects.exists())

    def test_publish_ready_publishes_lesson_with_video_and_visible_task(self):
        ready_spec, not_ready_spec = SPECS_BY_TASK[4]
        self._add_visible_assignment(ready_spec)

        report = loader.load_part1_lessons([4], publish_ready=True)

        lesson = Lesson.objects.get(
            node__code=ready_spec.node_code, title=ready_spec.title
        )
        self.assertEqual(lesson.status, Lesson.Status.PUBLISHED)
        self.assertEqual(report.by_task[4].published, 1)
        self.assertEqual(report.published, 1)
        self.assertEqual(
            [(item.node_code, item.reasons) for item in report.not_ready],
            [(not_ready_spec.node_code, ("нет задач в банке",))],
        )

    def test_publish_ready_keeps_lesson_without_video_draft_with_reason(self):
        spec = SPECS_BY_TASK[1][0]
        self._add_visible_assignment(spec)

        report = loader.load_part1_lessons([1], publish_ready=True)

        lesson = Lesson.objects.get(node__code=spec.node_code, title=spec.title)
        issue = next(item for item in report.not_ready if item.node_code == spec.node_code)
        self.assertEqual(lesson.status, Lesson.Status.DRAFT)
        self.assertEqual(issue.reasons, ("нет готового видео",))

    def test_publish_ready_keeps_lesson_without_tasks_draft_with_reason(self):
        spec = SPECS_BY_TASK[4][0]

        report = loader.load_part1_lessons([4], publish_ready=True)

        lesson = Lesson.objects.get(node__code=spec.node_code, title=spec.title)
        issue = next(item for item in report.not_ready if item.node_code == spec.node_code)
        self.assertEqual(lesson.status, Lesson.Status.DRAFT)
        self.assertEqual(issue.reasons, ("нет задач в банке",))

    def test_publish_ready_does_not_touch_published_or_archived_lessons(self):
        specs = SPECS_BY_TASK[4]
        loader.load_part1_lessons([4])
        lessons = [
            Lesson.objects.get(node__code=spec.node_code, title=spec.title)
            for spec in specs
        ]
        lessons[0].status = Lesson.Status.PUBLISHED
        lessons[0].save(update_fields=["status"])
        lessons[1].status = Lesson.Status.ARCHIVED
        lessons[1].save(update_fields=["status"])
        for spec in specs:
            self._add_visible_assignment(spec)

        report = loader.load_part1_lessons([4], publish_ready=True)

        for lesson, status in zip(
            lessons, (Lesson.Status.PUBLISHED, Lesson.Status.ARCHIVED)
        ):
            lesson.refresh_from_db()
            self.assertEqual(lesson.status, status)
        self.assertEqual(report.published, 0)
        self.assertEqual(report.not_ready, [])

    def test_publish_ready_dry_run_reports_and_rolls_back_publication(self):
        for spec in SPECS_BY_TASK[4]:
            self._add_visible_assignment(spec)
        output = StringIO()

        call_command(
            "load_part1_lessons",
            "--task",
            "4",
            "--publish-ready",
            "--dry-run",
            stdout=output,
        )

        self.assertIn("опубликовано уроков 2", output.getvalue())
        self.assertIn("Сухой прогон: изменения не сохранены", output.getvalue())
        self.assertFalse(Lesson.objects.exists())

    def test_publish_ready_rerun_is_idempotent(self):
        for spec in SPECS_BY_TASK[4]:
            self._add_visible_assignment(spec)

        first = loader.load_part1_lessons([4], publish_ready=True)
        second = loader.load_part1_lessons([4], publish_ready=True)

        self.assertEqual(first.published, 2)
        self.assertEqual(second.published, 0)
        self.assertEqual(second.skipped_published, 2)
        self.assertFalse(Lesson.objects.exclude(status=Lesson.Status.PUBLISHED).exists())

    def test_publish_all_publishes_draft_without_video_or_tasks(self):
        spec = SPECS_BY_TASK[1][0]
        registry = {1: (spec,)}

        with patch.object(loader, "SPECS_BY_TASK", registry):
            report = loader.load_part1_lessons([1], publish_all=True)

        lesson = Lesson.objects.get(node__code=spec.node_code, title=spec.title)
        self.assertEqual(lesson.status, Lesson.Status.PUBLISHED)
        self.assertEqual(report.published, 1)
        self.assertEqual(report.not_ready, [])
        self.assertEqual(
            report.published_with_gaps[0].reasons,
            ("опубликовано без видео", "опубликовано без задач в банке"),
        )
        report_text = "\n".join(report.lines())
        self.assertIn("опубликовано без видео", report_text)
        self.assertIn("опубликовано без задач в банке", report_text)

    def test_publish_all_does_not_touch_published_or_archived_lessons(self):
        specs = SPECS_BY_TASK[4]
        loader.load_part1_lessons([4])
        lessons = [
            Lesson.objects.get(node__code=spec.node_code, title=spec.title)
            for spec in specs
        ]
        lessons[0].status = Lesson.Status.PUBLISHED
        lessons[0].save(update_fields=["status"])
        lessons[1].status = Lesson.Status.ARCHIVED
        lessons[1].save(update_fields=["status"])

        report = loader.load_part1_lessons([4], publish_all=True)

        for lesson, status in zip(
            lessons, (Lesson.Status.PUBLISHED, Lesson.Status.ARCHIVED)
        ):
            lesson.refresh_from_db()
            self.assertEqual(lesson.status, status)
        self.assertEqual(report.published, 0)
        self.assertEqual(report.published_with_gaps, [])

    def test_publish_all_dry_run_reports_and_rolls_back_publication(self):
        output = StringIO()

        call_command(
            "load_part1_lessons",
            "--task",
            "4",
            "--publish-all",
            "--dry-run",
            stdout=output,
        )

        text = output.getvalue()
        self.assertIn("опубликовано уроков 2", text)
        self.assertIn("опубликовано без задач в банке", text)
        self.assertIn("Сухой прогон: изменения не сохранены", text)
        self.assertFalse(Lesson.objects.exists())

    def test_publish_flags_are_mutually_exclusive(self):
        with self.assertRaisesMessage(CommandError, "взаимоисключающие"):
            call_command(
                "load_part1_lessons",
                "--task",
                "4",
                "--publish-ready",
                "--publish-all",
                stdout=StringIO(),
            )

        self.assertFalse(Lesson.objects.exists())

    def test_publish_all_rerun_is_idempotent(self):
        first = loader.load_part1_lessons([4], publish_all=True)
        second = loader.load_part1_lessons([4], publish_all=True)

        self.assertEqual(first.published, 2)
        self.assertEqual(second.published, 0)
        self.assertEqual(second.skipped_published, 2)
        self.assertFalse(Lesson.objects.exclude(status=Lesson.Status.PUBLISHED).exists())

    def test_video_checklist_writes_nothing_and_lists_files(self):
        output = StringIO()

        with patch(
            "apps.content.management.commands.load_part1_lessons.read_manifest",
            return_value={},
        ):
            call_command(
                "load_part1_lessons",
                "--task",
                "5",
                "--video-checklist",
                stdout=output,
            )

        text = output.getvalue()
        self.assertIn("ЕГЭ №5 · Независимые события", text)
        self.assertIn(
            "[нет ID] task5/вероятности сложных событий - Теория.mp4", text
        )
        self.assertFalse(Lesson.objects.exists())
        self.assertFalse(TheoryBlock.objects.exists())

    def test_video_checklist_marks_file_with_kinescope_id(self):
        path = SPECS_BY_TASK[5][0].video_files[0]
        output = StringIO()

        with patch(
            "apps.content.management.commands.load_part1_lessons.read_manifest",
            return_value={path: "video-5"},
        ):
            call_command(
                "load_part1_lessons",
                "--task",
                "5",
                "--video-checklist",
                stdout=output,
            )

        self.assertIn(f"[есть ID] {path}", output.getvalue())

    def test_all_specs_match_loaded_approved_graph_and_have_source_data(self):
        self.assertEqual(set(SPECS_BY_TASK), {1, 4, 5, 6, 7, 8, 9, 10, 11})
        approved = {
            skill["code"]: set(skill["ege_task_numbers"]) for skill in SKILLS
        }
        nodes = KnowledgeNode.objects.in_bulk(field_name="code")
        node_codes = [
            spec.node_code
            for specs in SPECS_BY_TASK.values()
            for spec in specs
        ]
        self.assertEqual(len(node_codes), len(set(node_codes)))
        self.assertFalse(set(node_codes) & loader._TASK12_NODE_CODES)

        for task_number, specs in SPECS_BY_TASK.items():
            for spec in specs:
                with self.subTest(task=task_number, title=spec.title):
                    self.assertEqual(spec.task_number, task_number)
                    self.assertTrue(spec.sources)
                    self.assertTrue(spec.body.strip())
                    self.assertLessEqual(len(spec.body.strip()), 1200)
                    self.assertNotIn("PDF ", spec.body)
                    self.assertNotIn("методист", spec.body.lower())
                    self.assertNotRegex(
                        spec.body.lower(),
                        r"\b(?:pdf|ключ|стр\.?|страниц[а-я]*)\s*\d+",
                    )
                    # Формулы — LaTeX только внутри \( … \) или \[ … \]
                    # (решение 2026-11-29); «$» и команды вне формул запрещены.
                    self.assertNotIn("$", spec.body)
                    self.assertNotIn("`", spec.body)
                    self.assertEqual(spec.body.count("\\("), spec.body.count("\\)"))
                    outside = re.sub(r"\\\(.*?\\\)|\\\[.*?\\\]", "", spec.body, flags=re.DOTALL)
                    self.assertNotRegex(outside, r"\\[A-Za-z]+")
                    self.assertNotRegex(spec.body, r"<[A-Za-z!/][^>]*>")
                    self.assertNotRegex(spec.body, r"!\[[^\]]*\]\([^)]*\)")
                    for source_key, pages in spec.sources:
                        self.assertTrue(source_key)
                        self.assertTrue(pages)
                        self.assertTrue(all(page > 0 for page in pages))
                    node = nodes[spec.node_code]
                    self.assertFalse(node.is_group)
                    self.assertIn(task_number, node.ege_task_numbers)
                    self.assertIn(task_number, approved[spec.node_code])

    def test_new_task_sources_and_videos_match_reviewed_materials(self):
        source_page_counts = {
            "08": 24,
            "14": 27,
            "15": 112,
            "16": 43,
            "17": 64,
            "21": 32,
            "24": 28,
            "25": 35,
            "26": 11,
        }
        final_videos = {
            "Задание 8/итог/геометрический смысл производной.mp4",
            "Задание 8/итог/первообразные.mp4",
            "Задание 8/итог/производная.mp4",
            "Задание 9/Видео/итоговые/иррациональные итог 9.mp4",
            "Задание 9/Видео/итоговые/Квадратные прикладные задачи.mp4",
            "Задание 9/Видео/итоговые/логи итог 9.mp4",
            "Задание 9/Видео/итоговые/подстановка введение.mp4",
            "Задание 9/Видео/итоговые/показательные итог.mp4",
            "Задание 9/Видео/итоговые/рациональные 9.mp4",
            "Задание 10/итог/арифмет.mp4",
            "Задание 10/итог/движение по воде.mp4",
            "Задание 10/итог/движение по кругу.mp4",
            "Задание 10/итог/движение по прямой.mp4",
            "Задание 10/итог/относительное движение.mp4",
            "Задание 10/итог/смеси и сплавы.mp4",
            "Задание 10/итог/совместная работа.mp4",
            "Задание 11/квадратичная функция.mp4",
            "Задание 11/линейная функция.mp4",
            "Задание 11/логи.mp4",
        }
        allowed_source_keys = {
            1: {"15", "21", "26"},
            8: {"24"},
            9: {"14"},
            10: {"08", "16", "17"},
            11: {"25"},
        }

        for task_number in (1, 8, 9, 10, 11):
            self.assertTrue(SPECS_BY_TASK[task_number])
            for spec in SPECS_BY_TASK[task_number]:
                with self.subTest(task=task_number, title=spec.title):
                    self.assertTrue(set(spec.video_files) <= final_videos)
                    if task_number == 1:
                        self.assertEqual(spec.video_files, ())
                    self.assertTrue(
                        {
                            source_key
                            for source_key, _pages in spec.sources
                        } <= allowed_source_keys[task_number]
                    )
                    for source_key, pages in spec.sources:
                        self.assertIn(source_key, source_page_counts)
                        self.assertTrue(
                            all(
                                page <= source_page_counts[source_key]
                                for page in pages
                            )
                        )

