"""Student-visible lesson materials: the methodist's slides and the text conspect."""

from __future__ import annotations

from .models import ConspectPage, Lesson, TheoryBlock


def published_learning_materials(node) -> dict[str, list]:
    """Return the published slides and text conspect of a node.

    Both are shown: most lessons have only one or two slides, and the text
    conspect complements them (product decision of 2026-11-29).
    """
    pages = list(
        ConspectPage.objects.filter(
            lesson__node=node,
            lesson__status=Lesson.Status.PUBLISHED,
        )
        .select_related("lesson")
        .order_by("lesson__order", "lesson_id", "order", "id")
    )
    theory_blocks = list(
        TheoryBlock.objects.filter(
            lesson__node=node,
            lesson__status=Lesson.Status.PUBLISHED,
        )
        .select_related("lesson")
        .order_by("lesson__order", "lesson_id", "order", "id")
    )
    return {"conspect_pages": pages, "theory_blocks": theory_blocks}
