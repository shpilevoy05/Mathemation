"""Идемпотентная загрузка методического банка заданий WBS."""

from __future__ import annotations

from dataclasses import dataclass, field
import math

from django.db import transaction

from apps.exams.blueprint import TASKS as BLUEPRINT_TASKS
from apps.knowledge.models import KnowledgeNode

from .approved_wbs import approved_items
from .models import Assignment, AssignmentSkillTag
from .wbs_assignments import normalize_answer


class MissingKnowledgeNodesError(ValueError):
    def __init__(self, codes: list[str]):
        self.codes = codes
        super().__init__(", ".join(codes))


class FigureValidationError(ValueError):
    """Одна или несколько спецификаций рисунков не прошли проверку."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


@dataclass
class WBSNumberReport:
    created: int = 0
    updated: int = 0
    unchanged: int = 0


@dataclass
class WBSLoadReport:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    tags_created: int = 0
    tags_updated: int = 0
    tags_deleted: int = 0
    by_number: dict[int, WBSNumberReport] = field(default_factory=dict)

    def lines(self) -> list[str]:
        lines = [
            (
                f"Задания: создано {self.created}, обновлено {self.updated}, "
                f"без изменений {self.unchanged}."
            ),
            (
                f"Теги навыков: создано {self.tags_created}, обновлено {self.tags_updated}, "
                f"удалено {self.tags_deleted}."
            ),
        ]
        lines.extend(
            f"№{number}: создано {counts.created}, обновлено {counts.updated}, "
            f"без изменений {counts.unchanged}."
            for number, counts in sorted(self.by_number.items())
        )
        return lines


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_pair(value: object, *, integers: bool, label: str) -> None:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"{label} должен быть парой координат")
    predicate = (
        (lambda part: isinstance(part, int) and not isinstance(part, bool))
        if integers
        else _is_number
    )
    if not all(predicate(part) for part in value):
        kind = "целые числа" if integers else "числа"
        raise ValueError(f"координаты {label} должны быть: {kind}")


def _validate_named_pairs(value: object, *, integers: bool, label: str) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{label} должен быть объектом")
    for name, pair in value.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"имя в {label} должно быть непустой строкой")
        _validate_pair(pair, integers=integers, label=f"{label}.{name}")


def _function_value(kind: str, figure: dict, x: float) -> float:
    if kind == "linear":
        return figure["k"] * x + figure["b"]
    if kind == "quadratic":
        return figure["a"] * x * x + figure["b"] * x + figure["c"]
    if kind == "hyperbola":
        return figure["k"] / (x + figure["shift"]) + figure["c"]
    if kind == "sqrt":
        return figure["a"] * math.sqrt(x + figure["shift"]) + figure["c"]
    if kind == "exp":
        return figure["base"] ** (x + figure["shift"]) + figure["c"]
    return math.log(x + figure["shift"], figure["base"]) + figure["c"]


def validate_figure(figure: object) -> None:
    """Проверить одну спецификацию рисунка, включая точки на функции."""
    if not isinstance(figure, dict):
        raise ValueError("спецификация рисунка должна быть объектом")
    figure_type = figure.get("type")
    if figure_type == "grid":
        allowed = {"type", "points", "arrows", "vectors"}
        unknown = set(figure) - allowed
        if unknown:
            raise ValueError(f"неизвестные поля grid: {', '.join(sorted(unknown))}")
        if not any(key in figure for key in ("points", "arrows", "vectors")):
            raise ValueError("grid должен содержать points, arrows или vectors")
        if "points" in figure:
            _validate_named_pairs(figure["points"], integers=True, label="points")
        if "vectors" in figure:
            _validate_named_pairs(figure["vectors"], integers=True, label="vectors")
        if "arrows" in figure:
            arrows = figure["arrows"]
            if not isinstance(arrows, list):
                raise ValueError("arrows должен быть списком")
            for arrow in arrows:
                if (
                    not isinstance(arrow, list)
                    or len(arrow) != 2
                    or not all(isinstance(name, str) and name for name in arrow)
                ):
                    raise ValueError("каждая стрелка должна содержать два имени точек")
        return
    if figure_type != "function":
        raise ValueError(f"неизвестный тип рисунка: {figure_type!r}")

    kind = figure.get("kind")
    params_by_kind = {
        "linear": {"k", "b"},
        "quadratic": {"a", "b", "c"},
        "hyperbola": {"k", "shift", "c"},
        "sqrt": {"a", "shift", "c"},
        "exp": {"base", "shift", "c"},
        "log": {"base", "shift", "c"},
    }
    if kind not in params_by_kind:
        raise ValueError(f"неизвестный вид функции: {kind!r}")
    params = params_by_kind[kind]
    required = {"type", "kind", "points", *params}
    allowed = required | {"asymptotes"}
    missing = required - set(figure)
    unknown = set(figure) - allowed
    if missing:
        raise ValueError(f"нет полей функции: {', '.join(sorted(missing))}")
    if unknown:
        raise ValueError(f"неизвестные поля функции: {', '.join(sorted(unknown))}")
    if not all(_is_number(figure[name]) for name in params):
        raise ValueError("параметры функции должны быть числами")
    if "asymptotes" in figure and not isinstance(figure["asymptotes"], bool):
        raise ValueError("asymptotes должен быть логическим значением")
    if kind in {"exp", "log"} and figure["base"] <= 0:
        raise ValueError("основание должно быть положительным")
    if kind == "log" and figure["base"] == 1:
        raise ValueError("основание логарифма не может быть равно 1")
    _validate_named_pairs(figure["points"], integers=False, label="points")
    for name, (x, y) in figure["points"].items():
        try:
            actual = _function_value(kind, figure, x)
        except (ValueError, ZeroDivisionError, OverflowError) as error:
            raise ValueError(f"точка {name} вне области определения функции") from error
        if not math.isclose(actual, y, rel_tol=0.0, abs_tol=1e-6):
            raise ValueError(
                f"точка {name} не лежит на функции: ожидалось {actual}, указано {y}"
            )


def _skill_weights(item: dict) -> dict[str, float]:
    weights: dict[str, float] = {}
    for skill in item["skills"]:
        weight = 1.0 if skill["role"] == "primary_step" else 0.5
        weights[skill["code"]] = max(weights.get(skill["code"], 0.0), weight)
    return weights


def _title(item: dict) -> str:
    family = item.get("family")
    return f"№{item['ege_task']}. {family}" if family else f"№{item['ege_task']}"


def _preflight(items: list[dict]) -> tuple[dict[str, KnowledgeNode], dict[str, str]]:
    skill_codes = sorted({skill["code"] for item in items for skill in item["skills"]})
    nodes = {
        node.code: node for node in KnowledgeNode.objects.filter(code__in=skill_codes)
    }
    missing = sorted(set(skill_codes) - nodes.keys())
    if missing:
        raise MissingKnowledgeNodesError(missing)

    figure_errors = []
    answers = {}
    title_limit = Assignment._meta.get_field("title").max_length
    for item in items:
        title = _title(item)
        if len(title) > title_limit:
            raise ValueError(f"Слишком длинный заголовок {item['wbs_id']}: {title!r}")
        answers[item["wbs_id"]] = normalize_answer(item["answer"])
        figure = item.get("figure")
        if figure is not None:
            try:
                validate_figure(figure)
            except ValueError as error:
                figure_errors.append(f"{item['wbs_id']}: {error}")
    if figure_errors:
        raise FigureValidationError(figure_errors)
    return nodes, answers


@transaction.atomic
def load_wbs_assignments(
    *, dry_run: bool = False, task_number: int | None = None
) -> WBSLoadReport:
    """Upsert all WBS banks by stable source reference without deleting tasks."""
    items = approved_items()
    if task_number is not None:
        items = [item for item in items if item["ege_task"] == task_number]
    nodes, answers = _preflight(items)
    difficulty_by_number = {
        number: difficulty
        for number, _part, _score, difficulty, _title_text in BLUEPRINT_TASKS
    }
    report = WBSLoadReport()
    for item in items:
        number = item["ege_task"]
        number_report = report.by_number.setdefault(number, WBSNumberReport())
        defaults = {
            "lesson": None,
            "title": _title(item),
            "statement": item["statement"],
            "correct_answer": answers[item["wbs_id"]],
            "answer_type": Assignment.AnswerType.NUMBER,
            "answer_spec": {},
            "figure": item.get("figure") or {},
            "reference_solution": item.get("reference_solution", ""),
            "exam_part": Assignment.Part.PART1,
            "difficulty": difficulty_by_number[number],
            "max_score": 1,
        }
        if item.get("figure"):
            # Арена пока отображает только текст задачи.
            defaults["arena_enabled"] = False
        assignment = Assignment.objects.filter(source_ref=item["wbs_id"]).first()
        is_new = assignment is None
        fields_changed = False
        if is_new:
            assignment = Assignment.objects.create(source_ref=item["wbs_id"], **defaults)
        else:
            changed_fields = []
            for field_name, value in defaults.items():
                if getattr(assignment, field_name) != value:
                    setattr(assignment, field_name, value)
                    changed_fields.append(field_name)
            if changed_fields:
                assignment.save(update_fields=changed_fields)
                fields_changed = True

        wanted = _skill_weights(item)
        current = {
            tag.node.code: tag for tag in assignment.skill_tags.select_related("node")
        }
        extra_codes = current.keys() - wanted.keys()
        if extra_codes:
            deleted, _details = assignment.skill_tags.filter(
                node__code__in=extra_codes
            ).delete()
            report.tags_deleted += deleted

        tags_changed = bool(extra_codes)
        for code, weight in wanted.items():
            tag = current.get(code)
            if tag is None:
                AssignmentSkillTag.objects.create(
                    assignment=assignment, node=nodes[code], weight=weight
                )
                report.tags_created += 1
                tags_changed = True
            elif tag.weight != weight:
                tag.weight = weight
                tag.save(update_fields=["weight"])
                report.tags_updated += 1
                tags_changed = True

        if is_new:
            report.created += 1
            number_report.created += 1
        elif fields_changed or tags_changed:
            report.updated += 1
            number_report.updated += 1
        else:
            report.unchanged += 1
            number_report.unchanged += 1

    if dry_run:
        transaction.set_rollback(True)
    return report
