"""Kinescope upload adapter for the versioned part-1 video manifest."""

from __future__ import annotations

import http.client
import json
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable
from urllib.parse import quote

from .models import Lesson
from .part1_lessons.kinescope_manifest import read_manifest, write_manifest
from .part1_lessons.loader import SPECS_BY_TASK


UPLOAD_HOST = "uploader.kinescope.io"
UPLOAD_PATH = "/v2/video"
UPLOAD_TIMEOUT_SECONDS = 60 * 60
UPLOAD_CHUNK_SIZE = 1024 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
ERROR_EXCERPT_LENGTH = 400


@dataclass(frozen=True)
class VideoCandidate:
    relative_path: str
    title: str


@dataclass(frozen=True)
class VideoUploadResult:
    relative_path: str
    status: str
    size_bytes: int | None = None
    video_id: str = ""
    detail: str = ""


@dataclass
class VideoUploadReport:
    results: list[VideoUploadResult] = field(default_factory=list)
    candidates: int = 0
    uploaded: int = 0
    existing: int = 0
    missing: int = 0
    failed: int = 0
    would_upload: int = 0

    def lines(self) -> list[str]:
        lines: list[str] = []
        for result in self.results:
            size = _format_size(result.size_bytes)
            if result.status == "uploaded":
                status = f"загружено, id {result.video_id}"
            elif result.status == "existing":
                status = f"уже в манифесте, id {result.video_id}"
            elif result.status == "would_upload":
                status = "будет загружено"
            elif result.status == "missing":
                status = "файл не найден"
            else:
                status = "ошибка"
                if result.detail:
                    status += f": {result.detail}"
            lines.append(f"- {result.relative_path} · {size} · {status}")
        lines.append(
            "Итого: кандидатов "
            f"{self.candidates}, загружено {self.uploaded}, уже в манифесте "
            f"{self.existing}, не найдено {self.missing}, ошибок {self.failed}, "
            f"к загрузке в сухом прогоне {self.would_upload}."
        )
        return lines


class KinescopeResponseError(Exception):
    """A safe, already-sanitized upload failure."""


def _all_specs():
    return tuple(
        spec
        for task_number in sorted(SPECS_BY_TASK)
        for spec in SPECS_BY_TASK[task_number]
    )


def video_candidates(*, include_all: bool = False) -> tuple[VideoCandidate, ...]:
    """Return distinct primary videos in stable registry order.

    By default a video is eligible when at least one exact part-1 lesson that
    uses it is currently published.  ``include_all`` instead includes every
    spec with a primary video.
    """
    specs = _all_specs()
    published_keys: set[tuple[str, str]] = set()
    if not include_all:
        published_keys = set(
            Lesson.objects.filter(status=Lesson.Status.PUBLISHED).values_list(
                "node__code", "title"
            )
        )

    first_by_path: dict[str, VideoCandidate] = {}
    eligible_paths: set[str] = set()
    for spec in specs:
        if not spec.video_files:
            continue
        relative_path = spec.video_files[0]
        first_by_path.setdefault(
            relative_path,
            VideoCandidate(relative_path=relative_path, title=spec.title),
        )
        if include_all or (spec.node_code, spec.title) in published_keys:
            eligible_paths.add(relative_path)

    return tuple(
        candidate
        for path, candidate in first_by_path.items()
        if path in eligible_paths
    )


def resolve_nfc_path(source_root: Path, relative_path: str) -> Path | None:
    """Resolve a trusted relative path while matching each segment in NFC."""
    normalized_text = relative_path.replace("\\", "/")
    relative = PurePosixPath(normalized_text)
    if relative.is_absolute() or not relative.parts:
        return None
    if any(part in ("", ".", "..") for part in relative.parts):
        return None

    try:
        root = source_root.resolve(strict=True)
    except OSError:
        return None
    current = root
    for raw_part in relative.parts:
        expected = unicodedata.normalize("NFC", raw_part)
        try:
            children = tuple(current.iterdir())
        except OSError:
            return None
        exact = [
            child
            for child in children
            if unicodedata.normalize("NFC", child.name) == expected
        ]
        matches = exact or [
            child
            for child in children
            if unicodedata.normalize("NFC", child.name).casefold()
            == expected.casefold()
        ]
        if len(matches) != 1:
            return None
        current = matches[0]

    try:
        resolved = current.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    return resolved if resolved.is_file() else None


def _ascii_header(value: str) -> str:
    """Encode Unicode header metadata as an RFC-3986 ASCII string."""
    normalized = unicodedata.normalize("NFC", value)
    return quote(normalized, safe="")


def _safe_excerpt(body: bytes, token: str) -> str:
    text = body[: ERROR_EXCERPT_LENGTH * 4].decode("utf-8", errors="replace")
    if token:
        text = text.replace(token, "[скрыто]")
    return " ".join(text.split())[:ERROR_EXCERPT_LENGTH]


def _extract_video_id(body: bytes) -> str:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise KinescopeResponseError("Kinescope вернул некорректный JSON") from error
    if not isinstance(payload, dict):
        raise KinescopeResponseError("в ответе Kinescope нет id видео")
    data = payload.get("data")
    video_id = data.get("id") if isinstance(data, dict) else None
    if video_id in (None, ""):
        video_id = payload.get("id")
    if video_id in (None, ""):
        raise KinescopeResponseError("в ответе Kinescope нет id видео")
    return str(video_id)


def upload_video(
    file_path: Path,
    *,
    token: str,
    parent_id: str,
    title: str,
    file_name: str,
    connection_factory: Callable[..., http.client.HTTPSConnection] | None = None,
) -> str:
    """Stream one file to Kinescope and return its video id."""
    factory = connection_factory or http.client.HTTPSConnection
    connection = factory(UPLOAD_HOST, timeout=UPLOAD_TIMEOUT_SECONDS)
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Parent-ID": parent_id,
        "X-Video-Title": _ascii_header(title),
        "X-File-Name": _ascii_header(file_name),
        "Content-Type": "application/octet-stream",
        "Content-Length": str(file_path.stat().st_size),
    }
    try:
        connection.putrequest("POST", UPLOAD_PATH)
        for name, value in headers.items():
            connection.putheader(name, value)
        connection.endheaders()
        with file_path.open("rb") as source:
            while True:
                chunk = source.read(UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                connection.send(chunk)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            body = response.read(ERROR_EXCERPT_LENGTH * 4)
            excerpt = _safe_excerpt(body, token)
            detail = f"HTTP {response.status}"
            if excerpt:
                detail += f": {excerpt}"
            raise KinescopeResponseError(detail)
        body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise KinescopeResponseError("ответ Kinescope слишком большой")
        return _extract_video_id(body)
    finally:
        connection.close()


def upload_lesson_videos(
    *,
    source_root: Path,
    token: str,
    parent_id: str,
    dry_run: bool = False,
    include_all: bool = False,
    limit: int | None = None,
    manifest_path: Path | None = None,
    connection_factory: Callable[..., http.client.HTTPSConnection] | None = None,
) -> VideoUploadReport:
    """Upload eligible primary videos and persist every returned id immediately."""
    manifest = read_manifest(manifest_path)
    candidates = video_candidates(include_all=include_all)
    report = VideoUploadReport(candidates=len(candidates))
    attempted = 0

    for candidate in candidates:
        existing_id = manifest.get(candidate.relative_path)
        if existing_id:
            report.existing += 1
            report.results.append(
                VideoUploadResult(
                    relative_path=candidate.relative_path,
                    status="existing",
                    video_id=existing_id,
                )
            )
            continue

        if limit is not None and attempted >= limit:
            continue
        attempted += 1
        file_path = resolve_nfc_path(source_root, candidate.relative_path)
        if file_path is None:
            report.missing += 1
            report.results.append(
                VideoUploadResult(
                    relative_path=candidate.relative_path,
                    status="missing",
                )
            )
            continue
        try:
            size_bytes = file_path.stat().st_size
        except OSError as error:
            report.failed += 1
            report.results.append(
                VideoUploadResult(
                    relative_path=candidate.relative_path,
                    status="failed",
                    detail=f"не удалось определить размер ({error.__class__.__name__})",
                )
            )
            continue

        if dry_run:
            report.would_upload += 1
            report.results.append(
                VideoUploadResult(
                    relative_path=candidate.relative_path,
                    status="would_upload",
                    size_bytes=size_bytes,
                )
            )
            continue

        try:
            video_id = upload_video(
                file_path,
                token=token,
                parent_id=parent_id,
                title=candidate.title or file_path.stem,
                file_name=PurePosixPath(candidate.relative_path.replace("\\", "/")).name,
                connection_factory=connection_factory,
            )
        except KinescopeResponseError as error:
            report.failed += 1
            report.results.append(
                VideoUploadResult(
                    relative_path=candidate.relative_path,
                    status="failed",
                    size_bytes=size_bytes,
                    detail=str(error).replace(token, "[скрыто]"),
                )
            )
            continue
        except (OSError, http.client.HTTPException) as error:
            report.failed += 1
            report.results.append(
                VideoUploadResult(
                    relative_path=candidate.relative_path,
                    status="failed",
                    size_bytes=size_bytes,
                    detail=f"сбой соединения ({error.__class__.__name__})",
                )
            )
            continue

        manifest[candidate.relative_path] = video_id
        write_manifest(manifest, manifest_path)
        report.uploaded += 1
        report.results.append(
            VideoUploadResult(
                relative_path=candidate.relative_path,
                status="uploaded",
                size_bytes=size_bytes,
                video_id=video_id,
            )
        )

    return report


def _format_size(size_bytes: int | None) -> str:
    if size_bytes is None:
        return "размер не проверялся"
    value = float(size_bytes)
    units = ("Б", "КиБ", "МиБ", "ГиБ", "ТиБ")
    unit = units[0]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            break
        value /= 1024
    return f"{value:.1f} {unit}"


__all__ = (
    "KinescopeResponseError",
    "VideoCandidate",
    "VideoUploadReport",
    "VideoUploadResult",
    "resolve_nfc_path",
    "upload_lesson_videos",
    "upload_video",
    "video_candidates",
)
