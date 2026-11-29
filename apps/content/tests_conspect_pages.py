from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from apps.knowledge.tests import make_node

from .management.commands import load_conspect_pages as command
from .models import ConspectPage, Lesson
from .part1_lessons.loader_types import DraftLessonSpec


def vp8x(width, height):
    """Smallest extended WebP header the loader can read a size from."""
    return (
        b"RIFF\x16\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00"
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )


WEBP_ONE = vp8x(1536, 864)
WEBP_TWO = vp8x(952, 1347)


class LoadConspectPagesTests(TestCase):
    def setUp(self):
        self.source_temp = TemporaryDirectory()
        self.media_temp = TemporaryDirectory()
        self.addCleanup(self.source_temp.cleanup)
        self.addCleanup(self.media_temp.cleanup)
        self.pages_dir = Path(self.source_temp.name)
        self.media_dir = Path(self.media_temp.name)
        self.settings_override = override_settings(MEDIA_ROOT=self.media_dir)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)

        self.node = make_node("conspect-command-node")
        self.spec = DraftLessonSpec(
            task_number=4,
            node_code=self.node.code,
            title="Урок с конспектом",
            body="Текст, который заменят страницы",
            sources=(("01", (2,)), ("02", (3,))),
        )
        self.lesson = Lesson.objects.create(
            node=self.node,
            title=self.spec.title,
            order=4,
            status=Lesson.Status.PUBLISHED,
        )
        registry_patch = patch.object(command, "SPECS_BY_TASK", {4: (self.spec,)})
        flagged_patch = patch.object(
            command, "flagged_pages_in_sources", return_value=()
        )
        selection_patch = patch.object(
            command,
            "select_conspect_pages",
            return_value=(("01", 2), ("02", 3)),
        )
        registry_patch.start()
        flagged_patch.start()
        selection_patch.start()
        self.addCleanup(registry_patch.stop)
        self.addCleanup(flagged_patch.stop)
        self.addCleanup(selection_patch.stop)

    def _write_source(self, key, page, content=WEBP_ONE):
        path = self.pages_dir / key / f"p{page:03}.webp"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def _run(self, *, dry_run=False):
        output = StringIO()
        args = ["load_conspect_pages", "--task", "4", "--pages-dir", self.pages_dir]
        if dry_run:
            args.append("--dry-run")
        call_command(*args, stdout=output)
        return output.getvalue()

    def test_creates_pages_in_source_order_and_is_idempotent(self):
        self._write_source("01", 2)
        self._write_source("02", 3, WEBP_TWO)

        first_output = self._run()
        pages = list(self.lesson.conspect_pages.all())
        self.assertEqual(
            [(page.source_key, page.source_page, page.order) for page in pages],
            [("01", 2, 1), ("02", 3, 2)],
        )
        self.assertEqual(pages[0].image.name, "conspects/01/p002.webp")
        self.assertEqual([(page.width, page.height) for page in pages], [(1536, 864), (952, 1347)])
        self.assertIn("Всего страниц конспекта: 2", first_output)

        second_output = self._run()

        self.assertEqual(ConspectPage.objects.count(), 2)
        self.assertIn("Изменений: 0", second_output)

    def test_reorders_and_deletes_pages_no_longer_selected(self):
        self._write_source("01", 2)
        self._write_source("02", 3)
        self._run()

        with patch.object(
            command, "select_conspect_pages", return_value=(("02", 3),)
        ):
            self._run()

        page = ConspectPage.objects.get()
        self.assertEqual((page.source_key, page.source_page, page.order), ("02", 3, 1))

    def test_dry_run_changes_neither_database_nor_storage(self):
        self._write_source("01", 2)
        self._write_source("02", 3)

        output = self._run(dry_run=True)

        self.assertFalse(ConspectPage.objects.exists())
        self.assertFalse((self.media_dir / "conspects").exists())
        self.assertIn("Сухой прогон", output)

    def test_missing_file_is_reported_and_skipped(self):
        self._write_source("01", 2)

        output = self._run()

        self.assertEqual(
            list(self.lesson.conspect_pages.values_list("source_key", "source_page")),
            [("01", 2)],
        )
        self.assertIn("p003.webp", output)

    def test_archived_lesson_is_not_changed(self):
        self.lesson.status = Lesson.Status.ARCHIVED
        self.lesson.save(update_fields=["status"])
        existing = ConspectPage.objects.create(
            lesson=self.lesson,
            image="conspects/old.webp",
            source_key="99",
            source_page=9,
            order=7,
        )
        self._write_source("01", 2)
        self._write_source("02", 3)

        output = self._run()

        existing.refresh_from_db()
        self.assertEqual(existing.order, 7)
        self.assertEqual(ConspectPage.objects.count(), 1)
        self.assertIn("Архивных уроков пропущено: 1", output)

    def test_unchanged_sha_does_not_rewrite_storage_file(self):
        self._write_source("01", 2)
        with patch.object(command, "select_conspect_pages", return_value=(("01", 2),)):
            self._run()
            storage = ConspectPage._meta.get_field("image").storage
            with patch.object(storage, "save", wraps=storage.save) as save:
                self._run()

        save.assert_not_called()

    def test_changed_bytes_replace_storage_file(self):
        source = self._write_source("01", 2)
        with patch.object(command, "select_conspect_pages", return_value=(("01", 2),)):
            self._run()
            source.write_bytes(WEBP_TWO)
            self._run()

        stored = self.media_dir / "conspects" / "01" / "p002.webp"
        self.assertEqual(stored.read_bytes(), WEBP_TWO)

    def test_existing_page_is_removed_when_its_source_file_disappears(self):
        source = self._write_source("01", 2)
        with patch.object(command, "select_conspect_pages", return_value=(("01", 2),)):
            self._run()
            source.unlink()
            self._run()

        self.assertFalse(ConspectPage.objects.exists())

    def test_missing_size_is_filled_for_an_existing_page(self):
        self._write_source("01", 2)
        self._write_source("02", 3, WEBP_TWO)
        self._run()
        ConspectPage.objects.update(width=None, height=None)

        output = self._run()

        self.assertEqual(
            sorted(ConspectPage.objects.values_list("width", "height")),
            [(952, 1347), (1536, 864)],
        )
        self.assertIn("размеров обновлено 2", output)
        self.assertIn("Изменений: 0", self._run())

    def test_unreadable_webp_stops_the_command_without_changes(self):
        self._write_source("01", 2, b"RIFF\x04\x00\x00\x00WEBPbroken")
        self._write_source("02", 3)

        with self.assertRaises(CommandError):
            self._run()
        self.assertFalse(ConspectPage.objects.exists())


class ConspectPageModelTests(TestCase):
    def test_unique_source_page_per_lesson(self):
        node = make_node("conspect-unique-node")
        lesson = Lesson.objects.create(node=node, title="Урок")
        page = ConspectPage.objects.create(
            lesson=lesson,
            image="conspects/01/p002.webp",
            source_key="01",
            source_page=2,
            order=1,
        )

        duplicate = ConspectPage(
            lesson=lesson,
            image="conspects/01/copy.webp",
            source_key="01",
            source_page=2,
            order=2,
        )

        with self.assertRaises(Exception):
            duplicate.full_clean()
        self.assertEqual(str(page), "01, стр. 2")
