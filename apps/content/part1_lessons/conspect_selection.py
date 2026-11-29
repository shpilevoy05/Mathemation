"""Pure selection rules for methodist conspect pages."""

from typing import Protocol

from .flagged_pages import FLAGGED_PAGES

WORKBOOK_KEYS = frozenset({"00", "06", "08", "19"})

_DUPLICATE_CANONICAL_KEYS = {
    "22": "01",
    "23": "02",
}
_REPLACEMENT_KEYS = frozenset({"21", "26"})


class ConspectSourceSpec(Protocol):
    sources: tuple[tuple[str, tuple[int, ...]], ...]


def _canonical_key(source_key: str) -> str:
    return _DUPLICATE_CANONICAL_KEYS.get(source_key, source_key)


def _is_flagged(source_key: str, source_page: int) -> bool:
    canonical_key = _canonical_key(source_key)
    return source_page in FLAGGED_PAGES.get(canonical_key, {})


def _eligible_sources(spec: ConspectSourceSpec):
    # The new triangle/quadrilateral decks replace the old task-1 deck "15"
    # only while at least one of their cited pages can be shown. When every
    # cited page of the new decks is hidden as flagged, the lesson falls back
    # to the correct pages of the old deck instead of losing its conspect.
    has_replacement = any(
        not _is_flagged(key, page)
        for key, pages in spec.sources
        if key in _REPLACEMENT_KEYS
        for page in pages
    )
    for source_key, pages in spec.sources:
        if source_key in WORKBOOK_KEYS:
            continue
        if source_key == "15" and has_replacement:
            continue
        yield source_key, pages


def select_conspect_pages(spec: ConspectSourceSpec) -> tuple[tuple[str, int], ...]:
    """Return visible ``(source_key, page)`` pairs in source order."""

    selected: list[tuple[str, int]] = []
    seen_content: set[tuple[str, int]] = set()
    for source_key, pages in _eligible_sources(spec):
        canonical_key = _canonical_key(source_key)
        for source_page in pages:
            content_key = (canonical_key, source_page)
            if content_key in seen_content:
                continue
            seen_content.add(content_key)
            if _is_flagged(source_key, source_page):
                continue
            selected.append((source_key, source_page))
    return tuple(selected)


def flagged_pages_in_sources(spec: ConspectSourceSpec) -> tuple[tuple[str, int], ...]:
    """Return eligible cited pages hidden specifically because they are flagged."""

    hidden: list[tuple[str, int]] = []
    seen_content: set[tuple[str, int]] = set()
    for source_key, pages in _eligible_sources(spec):
        canonical_key = _canonical_key(source_key)
        for source_page in pages:
            content_key = (canonical_key, source_page)
            if content_key in seen_content:
                continue
            seen_content.add(content_key)
            if _is_flagged(source_key, source_page):
                hidden.append((source_key, source_page))
    return tuple(hidden)

