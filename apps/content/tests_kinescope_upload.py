import json
import unicodedata
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from apps.knowledge.markup_loader import load_markup
from apps.knowledge.models import KnowledgeNode

from .kinescope_upload import (
    VideoCandidate,
    resolve_nfc_path,
    upload_lesson_videos,
    video_candidates,
)
from .models import Lesson
from .part1_lessons.loader import SPECS_BY_TASK


class FakeResponse:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self.body = body

    def read(self, _amount=None):
        return self.body


def fake_connection_factory(status: int, body: bytes):
    class FakeConnection:
        instances = []

        def __init__(self, host, timeout):
            self.host = host
            self.timeout = timeout
            self.request = None
            self.headers = []
            self.sent = []
            self.closed = False
            self.__class__.instances.append(self)

        def putrequest(self, method, path):
            self.request = (method, path)

        def putheader(self, name, value):
            self.headers.append((name, value))

        def endheaders(self):
            return None

        def send(self, data):
            self.sent.append(data)

        def getresponse(self):
            return FakeResponse(status, body)

        def close(self):
            self.closed = True

    return FakeConnection


@override_settings(
    KINESCOPE_API_TOKEN="test-secret-token",
    KINESCOPE_PARENT_ID="parent-id",
)
class UploadLessonVideosCommandTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        load_markup("ege2027")

    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source_root = self.root / "course"
        self.source_root.mkdir()
        self.manifest_path = self.root / "kinescope_videos.json"
        manifest_patch = patch(
            "apps.content.part1_lessons.kinescope_manifest.MANIFEST_PATH",
            self.manifest_path,
        )
        manifest_patch.start()
        self.addCleanup(manifest_patch.stop)
        self.spec = SPECS_BY_TASK[5][0]

    def _published_lesson(self):
        return Lesson.objects.create(
            node=KnowledgeNode.objects.get(code=self.spec.node_code),
            title=self.spec.title,
            order=self.spec.task_number,
            status=Lesson.Status.PUBLISHED,
        )

    def _write_primary_video(self, data=b"video-bytes"):
        path = self.source_root.joinpath(*Path(self.spec.video_files[0]).parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_default_candidates_require_published_lesson_but_all_does_not(self):
        self.assertEqual(video_candidates(), ())
        all_paths = {
            candidate.relative_path
            for candidate in video_candidates(include_all=True)
        }
        self.assertIn(self.spec.video_files[0], all_paths)

        self._published_lesson()

        self.assertIn(
            self.spec.video_files[0],
            {candidate.relative_path for candidate in video_candidates()},
        )

    def test_success_streams_file_writes_manifest_and_sets_lesson_video(self):
        lesson = self._published_lesson()
        payload = b"streamed-video-content"
        self._write_primary_video(payload)
        connection = fake_connection_factory(
            201, b'{"data": {"id": "video-id-1"}}'
        )
        output = StringIO()

        with patch(
            "apps.content.kinescope_upload.http.client.HTTPSConnection",
            connection,
        ):
            call_command(
                "upload_lesson_videos",
                "--source-root",
                str(self.source_root),
                stdout=output,
            )

        self.assertEqual(
            json.loads(self.manifest_path.read_text(encoding="utf-8")),
            {self.spec.video_files[0]: "video-id-1"},
        )
        lesson.refresh_from_db()
        self.assertEqual(lesson.video_provider, Lesson.VideoProvider.KINESCOPE)
        self.assertEqual(lesson.video_url, "video-id-1")
        self.assertEqual(len(connection.instances), 1)
        request = connection.instances[0]
        self.assertEqual(request.request, ("POST", "/v2/video"))
        self.assertEqual(b"".join(request.sent), payload)
        self.assertTrue(request.closed)
        headers = dict(request.headers)
        self.assertEqual(headers["Authorization"], "Bearer test-secret-token")
        self.assertEqual(headers["Content-Length"], str(len(payload)))
        self.assertIn("%", headers["X-Video-Title"])
        for value in headers.values():
            value.encode("latin-1")
        self.assertIn("загружено, id video-id-1", output.getvalue())
        self.assertNotIn("test-secret-token", output.getvalue())

    def test_top_level_id_is_accepted(self):
        self._published_lesson()
        self._write_primary_video()
        connection = fake_connection_factory(200, b'{"id": "top-level-id"}')

        with patch(
            "apps.content.kinescope_upload.http.client.HTTPSConnection",
            connection,
        ):
            call_command(
                "upload_lesson_videos",
                "--source-root",
                str(self.source_root),
                stdout=StringIO(),
            )

        self.assertEqual(
            json.loads(self.manifest_path.read_text(encoding="utf-8")),
            {self.spec.video_files[0]: "top-level-id"},
        )

    def test_non_2xx_is_reported_without_writing_or_leaking_token(self):
        self._published_lesson()
        self._write_primary_video()
        connection = fake_connection_factory(
            403,
            b"denied test-secret-token by provider " + b"x" * (1024 * 1024 + 1),
        )
        output = StringIO()

        with patch(
            "apps.content.kinescope_upload.http.client.HTTPSConnection",
            connection,
        ):
            call_command(
                "upload_lesson_videos",
                "--source-root",
                str(self.source_root),
                stdout=output,
            )

        self.assertFalse(self.manifest_path.exists())
        self.assertIn("HTTP 403: denied [скрыто] by provider", output.getvalue())
        self.assertNotIn("test-secret-token", output.getvalue())
        self.assertGreater(Lesson.objects.count(), 1)

    def test_non_2xx_continues_with_the_next_file(self):
        candidates = (
            VideoCandidate("first.mp4", "Первый урок"),
            VideoCandidate("second.mp4", "Второй урок"),
        )
        (self.source_root / "first.mp4").write_bytes(b"first")
        (self.source_root / "second.mp4").write_bytes(b"second")
        responses = [
            (500, b"temporary failure"),
            (201, b'{"data": {"id": "second-id"}}'),
        ]

        def connection_factory(host, timeout):
            status, body = responses.pop(0)
            return fake_connection_factory(status, body)(host, timeout)

        with patch(
            "apps.content.kinescope_upload.video_candidates",
            return_value=candidates,
        ):
            report = upload_lesson_videos(
                source_root=self.source_root,
                token="test-secret-token",
                parent_id="parent-id",
                manifest_path=self.manifest_path,
                connection_factory=connection_factory,
            )

        self.assertEqual(report.failed, 1)
        self.assertEqual(report.uploaded, 1)
        self.assertEqual(
            json.loads(self.manifest_path.read_text(encoding="utf-8")),
            {"second.mp4": "second-id"},
        )

    def test_existing_manifest_entry_is_skipped_without_needing_local_file(self):
        lesson = self._published_lesson()
        self.manifest_path.write_text(
            json.dumps({self.spec.video_files[0]: "existing-id"}),
            encoding="utf-8",
        )
        output = StringIO()

        with patch(
            "apps.content.kinescope_upload.http.client.HTTPSConnection",
            side_effect=AssertionError("HTTP must not be called"),
        ):
            call_command(
                "upload_lesson_videos",
                "--source-root",
                str(self.source_root),
                stdout=output,
            )

        lesson.refresh_from_db()
        self.assertEqual(lesson.video_url, "existing-id")
        self.assertIn("уже в манифесте, id existing-id", output.getvalue())

    def test_missing_file_is_reported_and_skipped(self):
        self._published_lesson()
        output = StringIO()

        with patch(
            "apps.content.kinescope_upload.http.client.HTTPSConnection",
            side_effect=AssertionError("HTTP must not be called"),
        ):
            call_command(
                "upload_lesson_videos",
                "--source-root",
                str(self.source_root),
                stdout=output,
            )

        self.assertFalse(self.manifest_path.exists())
        self.assertIn("файл не найден", output.getvalue())

    def test_dry_run_lists_size_and_sends_nothing(self):
        lesson = self._published_lesson()
        self._write_primary_video(b"12345")
        output = StringIO()

        with patch(
            "apps.content.kinescope_upload.http.client.HTTPSConnection",
            side_effect=AssertionError("HTTP must not be called"),
        ):
            call_command(
                "upload_lesson_videos",
                "--source-root",
                str(self.source_root),
                "--dry-run",
                stdout=output,
            )

        lesson.refresh_from_db()
        self.assertEqual(lesson.video_url, "")
        self.assertEqual(Lesson.objects.count(), 1)
        self.assertFalse(self.manifest_path.exists())
        self.assertIn("5.0 Б", output.getvalue())
        self.assertIn("будет загружено", output.getvalue())
        self.assertIn("файлы не отправлялись", output.getvalue())

    @override_settings(KINESCOPE_API_TOKEN="", KINESCOPE_PARENT_ID="")
    def test_missing_settings_fail_before_http(self):
        with patch(
            "apps.content.kinescope_upload.http.client.HTTPSConnection",
            side_effect=AssertionError("HTTP must not be called"),
        ):
            with self.assertRaisesRegex(
                CommandError, "KINESCOPE_API_TOKEN.*KINESCOPE_PARENT_ID"
            ):
                call_command(
                    "upload_lesson_videos",
                    "--source-root",
                    str(self.source_root),
                    "--dry-run",
                    stdout=StringIO(),
                )


class NfcPathResolutionTests(TestCase):
    def test_each_path_segment_matches_nfd_disk_name(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory_nfc = "Задание"
            file_nfc = "арифмет.mp4"
            directory_nfd = unicodedata.normalize("NFD", directory_nfc)
            file_nfd = unicodedata.normalize("NFD", file_nfc)
            actual = root / directory_nfd / file_nfd
            actual.parent.mkdir()
            actual.write_bytes(b"x")

            resolved = resolve_nfc_path(
                root,
                f"{directory_nfc}/{file_nfc}",
            )

            self.assertEqual(resolved, actual.resolve())
