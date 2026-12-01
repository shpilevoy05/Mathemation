"""Explicit cleanup of content created by the legacy ``seed_demo`` command."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from django.db import transaction
from django.db.models.deletion import Collector, ProtectedError
from django.db.models import Exists, OuterRef

from apps.arena.models import MatchQuestion
from apps.billing.models import Promotion
from apps.content.models import (
    Assignment,
    AssignmentVersion,
    DailyChallenge,
    SolutionStep,
    TheoryQuestion,
)
from apps.diagnostics.models import DiagnosticTest
from apps.expert_review.models import SolutionStepMark
from apps.knowledge.markup.ege2027 import CLUSTERS as EGE2027_CLUSTERS
from apps.knowledge.models import KnowledgeNode, TopicCluster
from apps.mocks.models import MockExam
from apps.planning.models import StudyPlan, StudyPlanItem
from apps.practice.models import Attempt


DEMO_NODE_CODES = (
    "frac-powers", "roots-logs", "trig-values", "linear-quadratic",
    "exp-log-eq", "trig-eq", "log-ineq", "triangles", "circles",
    "polyhedra", "plane-angles", "classic-prob", "compound-prob",
    "random-variables", "deriv-graph", "extrema", "parameter", "vectors",
    "applied-formulas", "graph-formula", "word-problems", "personal-finance",
    "economics", "number-theory",
)

DEMO_CLUSTER_TITLES = (
    "Вычисления и преобразования", "Уравнения и неравенства", "Планиметрия",
    "Стереометрия", "Вероятность и статистика",
    "Производная и исследование функций", "Векторы", "Функции и графики",
    "Текстовые задачи", "Числа и их свойства",
)

DEMO_ASSIGNMENT_TITLES = (
    "Степени", "Дроби", "Логарифм", "Корень", "Синус",
    "Квадратное уравнение", "Показательное уравнение",
    "Прямоугольный треугольник", "Вписанный угол", "Объём куба", "Монета",
    "Два стрелка", "Знак производной", "Минимум функции", "Длина вектора",
    "Формула из физики", "График параболы", "Движение навстречу",
    "Математическое ожидание", "Дисперсия набора", "Семейный бюджет",
    "Тригонометрическое уравнение (задача 13)",
    "Угол между плоскостями (задача 14)",
    "Логарифмическое неравенство (задача 15)",
    "Задача с параметром (задача 18)",
    "Экономическая задача (задача 16)",
    "Числа и их свойства (задача 19)",
)

# The legacy loader had no ownership column. Exact prompt text is its only
# reliable marker; this deliberately does not use mutable answers or options.
DEMO_THEORY_PROMPTS = (
    "Чему равен log₂ 8?",
    "Как называется показатель степени, в которую нужно возвести основание, "
    "чтобы получить данное число?",
    "Чему равно значение выражения 2⁻³ · 2⁵?",
    "Чему равно значение выражения log₃ 27 − log₃ 3?",
    "Сколько градусов в угле величиной π/12 радиан?",
    "Сколько корней у уравнения x² = 9?",
    "Как называется выражение b² − 4ac для квадратного уравнения?",
    "Чему равна сумма корней уравнения x² − 7x + 10 = 0?",
    "Что происходит со знаком неравенства при умножении обеих частей "
    "на отрицательное число?",
    "При каком наименьшем натуральном a уравнение x² + a = 0 не имеет корней?",
    "Чему равна сумма углов треугольника в градусах?",
    "Как называется отрезок, соединяющий вершину треугольника с серединой "
    "противоположной стороны?",
    "Как называется луч, делящий угол пополам?",
    "Чему равен в градусах вписанный угол, опирающийся на диаметр?",
    "Как называется точка пересечения медиан треугольника?",
    "Сколько граней у куба?",
    "Как называется многогранник с двумя равными параллельными основаниями "
    "и боковыми гранями-параллелограммами?",
    "Во сколько раз объём конуса меньше объёма цилиндра с тем же основанием "
    "и той же высотой?",
    "Как называется перпендикуляр, опущенный из вершины пирамиды на плоскость основания?",
    "Сколько рёбер у треугольной пирамиды?",
    "Чему равна вероятность достоверного события?",
    "Как называется вероятность события при условии, что другое событие "
    "уже произошло?",
    "Сколько равновозможных исходов у броска двух игральных костей?",
    "Сумма вероятностей события и его … равна единице. Какого события?",
    "Чему равна вероятность выпадения ровно двух орлов при трёх бросках монеты?",
    "Чему равна производная функции y = x² в точке x = 3?",
    "Как называется точка, в которой производная меняет знак с плюса на минус?",
    "Чему равна производная постоянной функции?",
    "Как называется прямая, к которой график функции неограниченно "
    "приближается, но не достигает её?",
    "Производная в точке равна тангенсу угла наклона какой прямой к графику?",
    "Чему равно скалярное произведение перпендикулярных векторов?",
    "Как называется величина, у которой есть и длина, и направление?",
    "Чему равна длина вектора с координатами (3; 4)?",
    "Чему равно скалярное произведение векторов (1; 2) и (3; −1)?",
    "Как называется вектор, длина которого равна единице?",
    "Как называется график квадратичной функции?",
    "Как называется график функции y = k/x при k ≠ 0?",
    "Как называется функция, для которой f(−x) = f(x)?",
    "Наименьший положительный период функции y = sin x равен n·π. Чему равно n?",
    "Как называется значение аргумента, при котором функция обращается в ноль?",
    "Сколько процентов от числа составляет его половина?",
    "Как называется величина, равная отношению пути ко времени?",
    "Как называется величина, равная отношению объёма работы ко времени?",
    "Число увеличили на 20 %, а затем уменьшили на 20 %. Сколько процентов "
    "от исходного получилось?",
    "Скорость лодки по течению 15 км/ч, против течения — 9 км/ч. Чему равна "
    "скорость течения в км/ч?",
    "Какое наименьшее простое число?",
    "Как называется натуральное число, у которого ровно два делителя?",
    "Чему равен наибольший общий делитель чисел 12 и 18?",
    "Чему равно наименьшее общее кратное чисел 4 и 6?",
    "На какое наибольшее число всегда делится произведение трёх "
    "последовательных натуральных чисел?",
)

DIAGNOSTIC_TITLES = (
    "Входная диагностика (короткий срез по ключевым узлам)",
    "Входной полный пробник",
)
MOCK_TITLES = ("Пробник ЕГЭ №1",)


@dataclass(frozen=True)
class PurgePlan:
    object_counts: dict[str, int]
    rebuild_student_ids: tuple[int, ...]

    @property
    def total_objects(self) -> int:
        return sum(self.object_counts.values())


class UnsafeProtectedObjectsError(RuntimeError):
    pass


@dataclass
class _PurgeAnalysis:
    plan: PurgePlan
    blocker_batches: list[dict[type, set[int]]]


class _FilteringCollector(Collector):
    """Collector that treats already approved blocker cascades as pre-deleted."""

    def __init__(self, *args, ignored=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.ignored = ignored or {}

    def related_objects(self, related_model, related_fields, objs):
        queryset = super().related_objects(related_model, related_fields, objs)
        ignored_pks = self.ignored.get(related_model)
        if ignored_pks:
            queryset = queryset.exclude(pk__in=ignored_pks)
        return queryset


def _targets() -> dict[str, object]:
    nodes = KnowledgeNode.objects.filter(code__in=DEMO_NODE_CODES)
    assignments = Assignment.objects.filter(
        title__in=DEMO_ASSIGNMENT_TITLES, source_ref=""
    )
    theory = TheoryQuestion.objects.filter(prompt__in=DEMO_THEORY_PROMPTS)
    diagnostics = DiagnosticTest.objects.filter(title__in=DIAGNOSTIC_TITLES)
    mocks = MockExam.objects.filter(title__in=MOCK_TITLES)
    ege_titles = {row["title"] for row in EGE2027_CLUSTERS}
    clusters = TopicCluster.objects.filter(
        title__in=set(DEMO_CLUSTER_TITLES) - ege_titles
    ).filter(
        ~Exists(
            KnowledgeNode.objects.filter(cluster_id=OuterRef("pk")).exclude(pk__in=nodes)
        ),
        ~Exists(
            TheoryQuestion.objects.filter(cluster_id=OuterRef("pk")).exclude(pk__in=theory)
        ),
    )
    return {
        "nodes": nodes, "assignments": assignments, "theory": theory,
        "diagnostics": diagnostics, "mocks": mocks, "clusters": clusters,
        "promotions": Promotion.objects.filter(code="START10"),
    }


def _root_pks(targets) -> dict[type, set[int]]:
    roots = defaultdict(set)
    for queryset in targets.values():
        roots[queryset.model].update(queryset.values_list("pk", flat=True))
    return dict(roots)


def _querysets(objects_by_model):
    for model, pks in objects_by_model.items():
        if pks:
            yield model._base_manager.filter(pk__in=pks)


def _collect(objects_by_model, *, ignored=None):
    collector = _FilteringCollector(using="default", ignored=ignored)
    try:
        for queryset in _querysets(objects_by_model):
            collector.collect(queryset, fail_on_restricted=False)
    except ProtectedError as error:
        return collector, set(error.protected_objects)

    restricted = set()
    for model, instances in collector.data.items():
        collector.clear_restricted_objects_from_set(model, instances)
    for queryset in collector.fast_deletes:
        collector.clear_restricted_objects_from_queryset(queryset.model, queryset)
    for fields in collector.restricted_objects.values():
        for instances in fields.values():
            restricted.update(instances)
    return collector, restricted


def _collector_pks(collector):
    result = defaultdict(set)
    for model, instances in collector.data.items():
        result[model].update(obj.pk for obj in instances)
    for queryset in collector.fast_deletes:
        result[queryset.model].update(queryset.values_list("pk", flat=True))
    return dict(result)


def _merge_pks(*collections):
    merged = defaultdict(set)
    for collection in collections:
        for model, pks in collection.items():
            merged[model].update(pks)
    return dict(merged)


def _safe_blocker_root(obj, targets):
    demo_assignment_ids = set(targets["assignments"].values_list("pk", flat=True))
    demo_node_ids = set(targets["nodes"].values_list("pk", flat=True))
    demo_theory_ids = set(targets["theory"].values_list("pk", flat=True))

    if isinstance(obj, Attempt):
        version_is_demo = (
            obj.assignment_version_id is None
            or obj.assignment_version.assignment_id in demo_assignment_ids
        )
        if obj.assignment_id in demo_assignment_ids and version_is_demo:
            return obj
    elif isinstance(obj, AssignmentVersion):
        if obj.assignment_id in demo_assignment_ids:
            return obj
    elif isinstance(obj, DailyChallenge):
        if obj.assignment_id in demo_assignment_ids:
            return obj
    elif isinstance(obj, MatchQuestion):
        if (
            obj.assignment_id in demo_assignment_ids
            or obj.theory_id in demo_theory_ids
        ):
            return obj.match
    elif isinstance(obj, SolutionStep):
        if obj.path.assignment_id in demo_assignment_ids:
            return obj
    elif isinstance(obj, SolutionStepMark):
        if obj.step.path.assignment_id in demo_assignment_ids:
            return obj
    elif isinstance(obj, KnowledgeNode):
        if obj.pk in demo_node_ids:
            return obj
    return None


def _unsafe_error(objects):
    details = ", ".join(
        f"{obj._meta.label}(pk={obj.pk})" for obj in sorted(
            objects, key=lambda item: (item._meta.label, item.pk)
        )
    )
    return UnsafeProtectedObjectsError(
        "Очистка остановлена: защищённые объекты принадлежат недемо-контенту "
        f"или имеют неизвестный тип связи: {details}. База не изменена."
    )


def _approve_blockers(protected, targets, approved, batches):
    batch = defaultdict(set)
    unsafe = []
    for obj in protected:
        root = _safe_blocker_root(obj, targets)
        if root is None:
            unsafe.append(obj)
            continue
        if root.pk not in approved.get(type(root), set()):
            batch[type(root)].add(root.pk)
    if unsafe:
        raise _unsafe_error(unsafe)
    if not batch:
        raise _unsafe_error(protected)
    batch = dict(batch)
    batches.append(batch)
    for model, pks in batch.items():
        approved.setdefault(model, set()).update(pks)


def _counts(*collectors):
    all_pks = _merge_pks(*(_collector_pks(collector) for collector in collectors))
    return {
        model._meta.label: len(pks)
        for model, pks in sorted(all_pks.items(), key=lambda item: item[0]._meta.label)
        if pks
    }


def _analyze_purge() -> _PurgeAnalysis:
    target = _targets()
    roots = _root_pks(target)
    approved = {}
    batches = []

    while True:
        approved_collector, protected = _collect(approved, ignored=approved)
        if protected:
            _approve_blockers(protected, target, approved, batches)
            continue
        approved_cascade = _collector_pks(approved_collector)
        main_collector, protected = _collect(roots, ignored=approved_cascade)
        if protected:
            _approve_blockers(protected, target, approved, batches)
            continue
        break

    nodes = target["nodes"]
    active_items = StudyPlanItem.objects.filter(
        node__in=nodes, plan__status=StudyPlan.Status.ACTIVE
    )
    rebuild_ids = tuple(
        active_items.order_by("plan__student_id")
        .values_list("plan__student_id", flat=True)
        .distinct()
    )
    plan = PurgePlan(_counts(approved_collector, main_collector), rebuild_ids)
    return _PurgeAnalysis(plan, batches)


def build_purge_plan() -> PurgePlan:
    return _analyze_purge().plan


@transaction.atomic
def execute_purge() -> PurgePlan:
    """Delete the currently matching legacy records in one transaction."""
    analysis = _analyze_purge()
    for batch in reversed(analysis.blocker_batches):
        for queryset in _querysets(batch):
            queryset.delete()

    collector, protected = _collect(_root_pks(_targets()))
    if protected:
        raise _unsafe_error(protected)
    collector.delete()
    return analysis.plan
