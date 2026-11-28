"""Банк заданий WBS в утверждённой нумерации, с исходными идентификаторами."""

from apps.knowledge.approved_numbering_2027 import APPROVED_NUMBER

from .task12_examples import EXAMPLES
from .wbs_assignments import ASSIGNMENTS
from .wbs_task_bank import TASKS


def approved_items():
    renumbered = [
        dict(item, ege_task=APPROVED_NUMBER[item["ege_task"]])
        for item in (*ASSIGNMENTS, *TASKS)
    ]
    return [*renumbered, *EXAMPLES]
