"""Tests for methodist conspect page selection."""

import re
from types import SimpleNamespace

from django.test import SimpleTestCase

from apps.content.part1_lessons.conspect_selection import (
    WORKBOOK_KEYS,
    flagged_pages_in_sources,
    select_conspect_pages,
)
from apps.content.part1_lessons.flagged_pages import FLAGGED_PAGES
from apps.content.part1_lessons.loader import SPECS_BY_TASK


class ConspectPageSelectionTests(SimpleTestCase):
    @staticmethod
    def spec(*sources):
        return SimpleNamespace(sources=sources)

    def test_workbook_decks_are_skipped(self):
        spec = self.spec(
            ("00", (1,)),
            ("06", (2,)),
            ("08", (3,)),
            ("19", (4,)),
            ("03", (6,)),
        )

        self.assertEqual(WORKBOOK_KEYS, frozenset({"00", "06", "08", "19"}))
        self.assertEqual(select_conspect_pages(spec), (("03", 6),))

    def test_duplicate_decks_keep_first_page_content_occurrence(self):
        spec = self.spec(
            ("22", (4, 7)),
            ("01", (4, 5)),
            ("02", (6,)),
            ("23", (6, 7)),
        )

        self.assertEqual(
            select_conspect_pages(spec),
            (("22", 4), ("22", 7), ("01", 5), ("02", 6), ("23", 7)),
        )

    def test_new_geometry_deck_drops_all_old_deck_pages(self):
        with_triangle_replacement = self.spec(("15", (2, 4)), ("21", (2, 4)))
        with_quadrilateral_replacement = self.spec(("15", (52,)), ("26", (6, 9)))

        self.assertEqual(select_conspect_pages(with_triangle_replacement), (("21", 2), ("21", 4)))
        self.assertEqual(select_conspect_pages(with_quadrilateral_replacement), (("26", 6),))

    def test_old_deck_is_used_when_every_new_deck_page_is_flagged(self):
        spec = self.spec(("15", (61, 62)), ("26", (8,)))

        self.assertEqual(select_conspect_pages(spec), (("15", 61),))
        self.assertEqual(flagged_pages_in_sources(spec), (("15", 62), ("26", 8)))

    def test_spelling_typos_do_not_hide_a_page(self):
        spec = self.spec(("26", (2, 6)), ("25", (3, 23)))

        self.assertEqual(
            select_conspect_pages(spec),
            (("26", 2), ("26", 6), ("25", 3), ("25", 23)),
        )

    def test_flagged_pages_are_dropped_and_reported(self):
        spec = self.spec(("24", (2, 3, 4)), ("25", (10, 4)))

        self.assertEqual(select_conspect_pages(spec), (("24", 2), ("24", 4), ("25", 4)))
        self.assertEqual(flagged_pages_in_sources(spec), (("24", 3), ("25", 10)))

    def test_flags_apply_to_duplicate_deck_copies(self):
        spec = self.spec(("22", (2, 4)), ("23", (3, 4)))

        self.assertEqual(select_conspect_pages(spec), (("22", 4), ("23", 4)))
        self.assertEqual(flagged_pages_in_sources(spec), (("22", 2), ("23", 3)))

    def test_source_and_page_order_is_preserved_while_deduplicating(self):
        spec = self.spec(("24", (5, 2, 5)), ("25", (7, 6)), ("24", (2, 8)))

        self.assertEqual(
            select_conspect_pages(spec),
            (("24", 5), ("24", 2), ("25", 7), ("25", 6), ("24", 8)),
        )


class FlaggedPagesRegistryTests(SimpleTestCase):
    def test_every_flagged_page_is_cited_by_sources_or_methodist_notes(self):
        cited_pages: set[tuple[str, int]] = set()
        reference_pattern = re.compile(
            r"PDF\s+(\d{2}),?\s+стр\.\s+([\d,\sи]+)",
            flags=re.IGNORECASE,
        )

        for specs in SPECS_BY_TASK.values():
            for spec in specs:
                for source_key, pages in spec.sources:
                    cited_pages.update((source_key, page) for page in pages)
                for note in spec.methodist_notes:
                    for source_key, page_list in reference_pattern.findall(note):
                        cited_pages.update(
                            (source_key, int(page))
                            for page in re.findall(r"\d+", page_list)
                        )

        missing = [
            (source_key, source_page)
            for source_key, pages in FLAGGED_PAGES.items()
            for source_page in pages
            if (source_key, source_page) not in cited_pages
        ]
        self.assertEqual(missing, [])

