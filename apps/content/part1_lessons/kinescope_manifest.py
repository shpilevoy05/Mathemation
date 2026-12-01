"""Versioned Kinescope ids for the finished part-1 lesson videos."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


MANIFEST_PATH = Path(__file__).with_name("kinescope_videos.json")


def read_manifest(path: Path | None = None) -> dict[str, str]:
    """Read the video-path to Kinescope-id mapping from the data manifest."""
    manifest_path = path or MANIFEST_PATH
    if not manifest_path.exists():
        return {}
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in data.items()
    ):
        raise ValueError("Kinescope manifest must contain a string-to-string object")
    return dict(data)


def write_manifest(videos: dict[str, str], path: Path | None = None) -> None:
    """Atomically write a deterministic UTF-8 video manifest."""
    manifest_path = path or MANIFEST_PATH
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=manifest_path.parent,
            prefix=f".{manifest_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(
                videos,
                temporary,
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
            )
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        temporary_path.replace(manifest_path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


__all__ = (
    "MANIFEST_PATH",
    "read_manifest",
    "write_manifest",
)
