"""Owner-approved assignment set for the entry diagnostic."""

from __future__ import annotations

from collections.abc import Iterable

from apps.content.wbs_assignments import ASSIGNMENTS
from apps.content.wbs_task_bank import TASKS


# Предложение лида на основе 235 минут на 20 заданий и темпа части 1
# в 60–90 минут; нормы должны быть подтверждены владельцем продукта.
TIME_NORMS = {
    1: 5,
    2: 4,
    3: 5,
    4: 3,
    5: 6,
    7: 4,
    8: 4,
    9: 4,
    10: 6,
    11: 8,
    12: 6,
}
BUDGET_MINUTES = 180
ENTRY_DIAGNOSTIC_TITLE = "Входная диагностика"

TASK_REFS = (
    "TASK-N1-017",
    "TASK-N1-052",
    "TASK-N1-066",
    "TASK-N1-078",
    "TASK-N1-079",
    "TASK-N1-096",
    "TASK-N1-100",
    "TASK-N1-105",
    "N2-006",
    "N2-008",
    "N2-017",
    "N2-025",
    "N2-031",
    "TASK-N3-003",
    "TASK-N3-025",
    "TASK-N3-065",
    "TASK-N3-079",
    "TASK-N3-088",
    "TASK-N3-089",
    "TASK-N3-095",
    "TASK-N4-017",
    "TASK-N4-025",
    "TASK-N4-032",
    "TASK-N5-040",
    "TASK-N5-063",
    "TASK-N7-018",
    "TASK-N7-029",
    "TASK-N7-032",
    "TASK-N7-045",
    "TASK-N8-023",
    "TASK-N8-047",
    "TASK-N8-063",
    "TASK-N9-031",
    "TASK-N10-012",
    "TASK-N11-015",
    "N11-014",
    "N11-017",
    "N11-019",
)

_EGE_NUMBER_BY_REF = {
    item["wbs_id"]: item["ege_task"] for item in (*ASSIGNMENTS, *TASKS)
}


def ege_number(ref: str) -> int:
    """Return authoritative EGE number from bank metadata, never from the id."""
    try:
        return _EGE_NUMBER_BY_REF[ref]
    except KeyError as error:
        raise ValueError(f"Неизвестная ссылка на WBS-задачу: {ref}") from error


def estimated_minutes(refs: Iterable[str]) -> int:
    return sum(TIME_NORMS[ege_number(ref)] for ref in refs)
