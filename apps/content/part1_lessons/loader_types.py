"""Value objects shared by the part-1 lesson registry modules."""

from dataclasses import dataclass


SourcePages = tuple[str, tuple[int, ...]]


@dataclass(frozen=True)
class DraftLessonSpec:
    task_number: int
    node_code: str
    title: str
    body: str
    sources: tuple[SourcePages, ...]
    video_files: tuple[str, ...] = ()
    methodist_notes: tuple[str, ...] = ()
