"""Study plan building and adaptation."""
from datetime import date, timedelta
from math import ceil

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from apps.engine.dto import EdgeDTO, EngineParams, NodeState
from apps.engine.planner import greedy_plan, study_cost_hours, topological_order
from apps.exams.services import max_primary_score, task_weights_for_nodes
from apps.grammar import ru_plural
from apps.knowledge.models import KnowledgeDependency, KnowledgeNode, SkillMastery
from apps.knowledge.services import mastery_map

from .models import (
    PlanChangeLog,
    StudyPlan,
    StudyPlanItem,
    Trajectory,
    TrajectoryTransition,
)
from .phases import EXAM, LEARNING, phase_for_date

def _engine_params(profile=None) -> EngineParams:
    return EngineParams(
        mastery_threshold=settings.MASTERY_THRESHOLD,
        decay_grace_days=settings.DECAY_GRACE_DAYS,
        decay_rate_per_day=settings.DECAY_RATE_PER_DAY,
        max_primary_score=max_primary_score(profile),
        hours_per_node=settings.HOURS_PER_NODE,
        attainable_mastery=settings.ATTAINABLE_MASTERY,
        plan_min_cost_share=settings.PLAN_MIN_COST_SHARE,
        bkt_alpha=settings.BKT_ALPHA,
        forecast_calibration_alpha=settings.FORECAST_CALIBRATION_ALPHA,
        theta_scale=settings.IRT_THETA_SCALE,
        b_step=settings.IRT_DIFFICULTY_STEP,
        default_discrimination=settings.IRT_DEFAULT_DISCRIMINATION,
        guess=settings.IRT_GUESS,
        review_intervals_days=tuple(settings.REVIEW_INTERVALS_DAYS),
        review_ease=settings.REVIEW_EASE,
        min_review_interval_days=settings.MIN_REVIEW_INTERVAL_DAYS,
        max_review_interval_days=settings.MAX_REVIEW_INTERVAL_DAYS,
        normalize_by_task_weights=profile is None,
    )


def _graph_edges(ids: set[int]) -> list[EdgeDTO]:
    """Передать движку только обязательные связи.

    Движок считает каждое ребро воротами: ждёт достижения ``min_mastery`` и
    принудительно включает неосвоенный предшественник в план. Поэтому только
    обязательные связи одновременно закрывают тему и задают порядок плана;
    желательные, поддерживающие и близкие связи в движок не передаются.
    """
    return [
        EdgeDTO(
            from_node_id=dependency.prerequisite_id,
            to_node_id=dependency.node_id,
            min_mastery=float(dependency.min_mastery),
        )
        for dependency in KnowledgeDependency.objects.filter(
            node_id__in=ids,
            prerequisite_id__in=ids,
            kind=KnowledgeDependency.Kind.PREREQUISITE,
        )
    ]


def _planned_nodes():
    """Узлы, которые вообще могут попасть в план.

    Папка складывается из детей и своей практики не имеет: занятия по ней не
    существует, и в расписании она была бы пустым пунктом.
    """
    return KnowledgeNode.objects.exclude(node_type=KnowledgeNode.NodeType.GROUP)


def _node_dto(node, mastery: float = 0.0) -> NodeState:
    return NodeState(
        node_id=node.id,
        mastery=float(mastery),
        last_practiced_at=None,
        weight=float(node.weight),
        cluster_weight=float(node.cluster.exam_weight),
        hours=float(node.effective_hours),
        is_embedded=node.is_embedded,
    )


def _topological_order(nodes):
    """Order nodes so prerequisites come first; ties broken by exam weight desc."""
    by_id = {n.id: n for n in nodes}
    ids = set(by_id)
    ordered = topological_order([_node_dto(node) for node in nodes], _graph_edges(ids))
    return [by_id[state.node_id] for state in ordered]


def _pending_nodes_and_params(student):
    """Неосвоенные узлы, mastery и параметры без затрат на сортировку."""
    masteries = mastery_map(student)
    mastered_node_ids = SkillMastery.objects.filter(student=student).filter(
        models.Q(peak_mastery__gte=settings.MASTERY_THRESHOLD)
        | models.Q(status=SkillMastery.Status.DECAYED)
    ).values_list("node_id", flat=True)
    nodes = list(
        _planned_nodes().exclude(pk__in=mastered_node_ids).select_related("cluster")
    )
    weight_set = task_weights_for_nodes(nodes)
    params = _engine_params(weight_set.profile)
    return nodes, masteries, weight_set, params


def _ordered_pending_nodes_and_params(student) -> tuple[list[KnowledgeNode], EngineParams]:
    """Неосвоенные узлы в порядке изучения (зависимости + вес в баллах).

    Используется и планировщиком, и симуляцией потолка прогноза.
    """
    nodes, masteries, weight_set, params = _pending_nodes_and_params(student)
    ids = {node.id for node in nodes}
    edges = _graph_edges(ids)
    by_id = {node.id: node for node in nodes}
    states = [_node_dto(node, masteries.get(node.id, 0.0)) for node in nodes]
    ordered = greedy_plan(states, edges, weight_set.weights, params)
    return [by_id[state.node_id] for state in ordered], params


def order_pending_nodes(student) -> list[KnowledgeNode]:
    """Несвоенные узлы в порядке изучения (зависимости + вес в баллах).

    Используется публичными тестами и симуляцией: детали параметров движка остаются внутри сервиса.
    """
    nodes, _params = _ordered_pending_nodes_and_params(student)
    return nodes


def preparation_start(student, fallback=None) -> date:
    """First-ever plan date, including archived plans; today before onboarding."""
    created_at = (
        StudyPlan.objects.filter(student=student)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    return timezone.localdate(created_at) if created_at else (fallback or timezone.localdate())


def plan_phase(student, on_date=None) -> dict:
    """Current plan phase and inclusive range for student-facing UI contexts."""
    on_date = on_date or timezone.localdate()
    plan_start = preparation_start(student)
    phase = phase_for_date(
        plan_start,
        student.exam_date,
        on_date,
        consolidation_weeks=settings.PLAN_CONSOLIDATION_WEEKS,
        exam_phase_weeks=settings.PLAN_EXAM_PHASE_WEEKS,
    )
    return {
        "phase": phase.code,
        "starts_on": phase.starts_on,
        "ends_on": phase.ends_on,
    }


def build_study_plan(student, reason: str = "initial") -> StudyPlan:
    """Build a plan from current mastery, dependencies and topic weights.

    Nodes already at/above MASTERY_THRESHOLD are skipped. Each node gets a
    lesson item and a practice item; items are spread over weeks by
    student.weekly_hours (assumption: 1 node ≈ HOURS_PER_NODE hours).
    """
    current = get_active_plan(student)
    trajectory = current.trajectory if current else None
    carried_items = _items_to_carry_into_new_plan(current, student.exam_date)
    if trajectory is None:
        latest_transition = (
            TrajectoryTransition.objects.filter(student=student)
            .select_related("to_trajectory")
            .first()
        )
        trajectory = latest_transition.to_trajectory if latest_transition else None

    StudyPlan.objects.filter(student=student, status=StudyPlan.Status.ACTIVE).update(
        status=StudyPlan.Status.ARCHIVED
    )
    plan = StudyPlan.objects.create(
        student=student,
        target_score=student.target_score,
        trajectory=trajectory,
    )

    carried_pairs = _copy_carried_items(carried_items, plan)
    _fill_plan_items(student, plan, trajectory, done_pairs=carried_pairs)
    _renumber_plan_items(plan)
    from apps.events.models import Event
    from apps.events.services import log_event

    log_event(
        Event.Type.PLAN_REBUILT,
        student=student,
        plan_id=plan.id,
        trajectory_id=trajectory.id if trajectory else None,
        reason=reason,
        is_major=reason != "initial",
    )
    return plan


def _items_to_carry_into_new_plan(plan: StudyPlan | None, exam_date) -> list[StudyPlanItem]:
    if plan is None:
        return []
    today = timezone.localdate()
    carried = plan.items.exclude(status=StudyPlanItem.Status.DONE).filter(
        models.Q(origin=StudyPlanItem.Origin.URGENT)
        | models.Q(origin=StudyPlanItem.Origin.MANUAL, due_date__gte=today)
    )
    if exam_date:
        carried = carried.filter(
            models.Q(due_date__isnull=True) | models.Q(due_date__lte=exam_date)
        )
    return list(carried.order_by("order"))


def _copy_carried_items(items: list[StudyPlanItem], plan: StudyPlan) -> set[tuple[int, str]]:
    carried_pairs = set()
    for item in items:
        if item.node_id and item.node.is_embedded:
            continue
        StudyPlanItem.objects.create(
            plan=plan,
            node_id=item.node_id,
            item_type=item.item_type,
            order=item.order,
            week_index=item.week_index,
            due_date=item.due_date,
            status=item.status,
            origin=item.origin,
            carried_from=item.carried_from,
            completed_at=item.completed_at,
        )
        if item.node_id:
            carried_pairs.add((item.node_id, item.item_type))
    return carried_pairs


def _weekly_hours(student, trajectory) -> int:
    return student.weekly_hours


def _node_cost_hours(node, mastery: float, params: EngineParams) -> float:
    return study_cost_hours(_node_dto(node, mastery), params)


def _calendar_week_start(value: date) -> date:
    from .schedule import WEEK_START

    return value - timedelta(days=(value.weekday() - WEEK_START) % 7)


def _week_index(value: date, schedule_start: date) -> int:
    """Calendar-week index relative to the window containing schedule_start."""
    return max(0, (value - _calendar_week_start(schedule_start)).days // 7)


def _week_days(
    schedule_start: date, week: int, exam_date: date | None = None
) -> list[date]:
    """Available dates in a Monday-Sunday planning window."""
    start = _calendar_week_start(schedule_start) + timedelta(days=7 * week)
    if week == 0:
        start = max(start, schedule_start)
    end = _calendar_week_start(schedule_start) + timedelta(days=7 * week + 6)
    if exam_date is not None:
        end = min(end, exam_date)
    if start > end:
        return []
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def _pack_day(
    days: list[date], used_by_day: dict[date, float], cost: float, daily_budget: float
) -> tuple[date | None, bool]:
    """Choose one day by the shared daily-budget rule.

    Returns the chosen day and whether it fits normally (including the one
    oversized unit allowed on an otherwise empty day). A caller that may move
    work to a later week can reject the least-loaded fallback.
    """
    for day in days:
        used = used_by_day.get(day, 0.0)
        if used + cost <= daily_budget or used == 0.0:
            return day, True
    if not days:
        return None, False
    return min(days, key=lambda day: (used_by_day.get(day, 0.0), day)), False


def _plan_item_cost_hours(
    item: StudyPlanItem, masteries: dict[int, float], params: EngineParams
) -> float:
    if item.item_type == StudyPlanItem.ItemType.MOCK:
        return float(settings.PLAN_MOCK_HOURS)
    if item.item_type == StudyPlanItem.ItemType.VARIANT:
        return float(settings.PLAN_VARIANT_HOURS)
    if item.item_type == StudyPlanItem.ItemType.REVIEW:
        return review_cost_hours(item.node)
    return _node_cost_hours(item.node, masteries.get(item.node_id, 0.0), params)


def review_cost_hours(node: KnowledgeNode) -> float:
    if node.is_embedded:
        return 0.0
    if node.is_micro_skill:
        return float(settings.PLAN_REVIEW_MICRO_HOURS)
    if node.exam_part == KnowledgeNode.Part.PART2:
        return float(settings.PLAN_REVIEW_PART2_HOURS)
    return float(settings.PLAN_REVIEW_PART1_HOURS)


def planned_checkpoint_specs(
    student,
    plan_start: date,
    today: date,
    exam_date,
    *,
    schedule_start: date | None = None,
):
    """Planned mock/variant checkpoints as ``(item_type, due_date, hours)``."""
    if exam_date is None:
        return []
    from apps.mocks.models import MockExam, MockExamResult

    last_full = (
        MockExamResult.objects.filter(
            student=student,
            exam__kind=MockExam.Kind.FULL,
            status=MockExamResult.Status.COMPLETED,
            completed_at__isnull=False,
        )
        .order_by("-completed_at")
        .values_list("completed_at", flat=True)
        .first()
    )
    first_due = (
        timezone.localdate(last_full) + timedelta(days=settings.PLAN_MOCK_INTERVAL_DAYS)
        if last_full
        else plan_start + timedelta(days=settings.PLAN_MOCK_FIRST_DAYS)
    )
    due = max(today, first_due)
    specs = []
    while due < exam_date:
        specs.append((StudyPlanItem.ItemType.MOCK, due, float(settings.PLAN_MOCK_HOURS)))
        due += timedelta(days=settings.PLAN_MOCK_INTERVAL_DAYS)

    variant_start = schedule_start or today
    mock_weeks = {
        _week_index(due_date, variant_start)
        for _, due_date, _ in specs
        if due_date >= variant_start
    }
    available_variants = (
        MockExam.objects.filter(
            kind=MockExam.Kind.PART1_VARIANT,
            is_active=True,
            is_showcase=False,
        )
        .exclude(
            results__student=student,
            results__status=MockExamResult.Status.COMPLETED,
        )
        .distinct()
        .count()
    )
    weeks_left = max(1, ceil((exam_date - variant_start).days / 7))
    for week in range(weeks_left):
        if available_variants <= 0 or week in mock_weeks:
            continue
        week_days = _week_days(variant_start, week, exam_date - timedelta(days=1))
        if not week_days:
            continue
        week_date = week_days[0]
        phase = phase_for_date(
            plan_start,
            exam_date,
            week_date,
            consolidation_weeks=settings.PLAN_CONSOLIDATION_WEEKS,
            exam_phase_weeks=settings.PLAN_EXAM_PHASE_WEEKS,
        )
        if phase.code != EXAM or week_date >= exam_date:
            continue
        specs.append(
            (
                StudyPlanItem.ItemType.VARIANT,
                week_date,
                float(settings.PLAN_VARIANT_HOURS),
            )
        )
        available_variants -= 1
    return sorted(specs, key=lambda spec: (spec[1], spec[0]))


def exam_values_for_nodes(nodes: list[KnowledgeNode]) -> dict[int, float]:
    """Primary-score value per node from the planner's exam-weight source."""
    values = {node.id: 0.0 for node in nodes}
    for task in task_weights_for_nodes(nodes).weights:
        weights = (
            [max(float(weight), 0.0) for weight in task.node_weights]
            if len(task.node_weights) == len(task.node_ids)
            else [1.0] * len(task.node_ids)
        )
        total = sum(weights)
        if not total:
            continue
        for node_id, weight in zip(task.node_ids, weights):
            values[node_id] = values.get(node_id, 0.0) + task.max_score * weight / total
    return values


def _fill_plan_items(
    student,
    plan: StudyPlan,
    trajectory,
    *,
    done_pairs=None,
    frozen_pairs=None,
    schedule_start: date | None = None,
    order_start: int = 0,
    review_week_share: float | None = None,
    final_review_week_share: float | None = None,
) -> int:
    """Разложить темы по неделям по выбранной нагрузке.

    Бюджет считается в часах, а не в темах: тема на четыре часа не должна
    занимать столько же места в неделе, сколько тема на два. В неделю кладётся
    ровно столько занятий, сколько человек успевает при своей загрузке.

    Уплотнять неделю, если до экзамена времени не хватает, нельзя: получится
    расписание, которое обещает выполнимость и её не даёт. То, что не влезает,
    в план не попадает и считается отдельно — это ровно та часть материала,
    которую не обещает и прогноз.
    """
    weekly_hours = max(1, _weekly_hours(student, trajectory))
    review_week_share = (
        settings.PLAN_REVIEW_WEEK_SHARE
        if review_week_share is None
        else review_week_share
    )
    final_review_week_share = (
        settings.PLAN_REVIEW_FINAL_SHARE
        if final_review_week_share is None
        else final_review_week_share
    )
    today = timezone.localdate()
    schedule_start = schedule_start or today
    plan_start = preparation_start(student, today)
    masteries = mastery_map(student)
    nodes, params = _ordered_pending_nodes_and_params(student)
    done_pairs = done_pairs or set()
    frozen_pairs = frozen_pairs or set()
    # Уже закрытые пункты не возвращаем: исключаем пару «тема + тип пункта», а
    # не тему целиком — закрытый урок не отменяет практику по той же теме.
    nodes = [
        node for node in nodes
        if any(
            (node.id, item_type) not in done_pairs
            for item_type in (StudyPlanItem.ItemType.LESSON, StudyPlanItem.ItemType.PRACTICE)
        )
    ]
    hours_per_week = float(weekly_hours)
    # Сколько недель осталось до экзамена. Без даты горизонта нет: план
    # раскладывается целиком.
    weeks_left = None
    if student.exam_date:
        weeks_left = max(0, ceil((student.exam_date - schedule_start).days / 7))

    order = order_start
    checkpoint_hours: dict[int, float] = {}
    review_hours: dict[int, float] = {}
    backlog_hours: dict[int, float] = {}
    learning_hours: dict[int, float] = {}
    used_by_day: dict[date, float] = {}
    daily_budget = hours_per_week / 7.0
    existing_checkpoints = list(
        plan.items.exclude(status=StudyPlanItem.Status.DONE)
        .filter(item_type__in=(StudyPlanItem.ItemType.MOCK, StudyPlanItem.ItemType.VARIANT))
        .order_by("due_date", "order")
    )
    existing_counts = {
        item_type: sum(1 for item in existing_checkpoints if item.item_type == item_type)
        for item_type in (StudyPlanItem.ItemType.MOCK, StudyPlanItem.ItemType.VARIANT)
    }
    for item in existing_checkpoints:
        if item.due_date is None or item.due_date < schedule_start:
            continue
        week = _week_index(item.due_date, schedule_start)
        cost = (
            float(settings.PLAN_MOCK_HOURS)
            if item.item_type == StudyPlanItem.ItemType.MOCK
            else float(settings.PLAN_VARIANT_HOURS)
        )
        checkpoint_hours[week] = checkpoint_hours.get(week, 0.0) + cost
        used_by_day[item.due_date] = used_by_day.get(item.due_date, 0.0) + cost

    skipped_existing = {StudyPlanItem.ItemType.MOCK: 0, StudyPlanItem.ItemType.VARIANT: 0}
    for item_type, due_date, cost in planned_checkpoint_specs(
        student,
        plan_start,
        today,
        student.exam_date,
        schedule_start=schedule_start,
    ):
        if skipped_existing[item_type] < existing_counts[item_type]:
            skipped_existing[item_type] += 1
            continue
        if due_date < schedule_start:
            continue
        week = _week_index(due_date, schedule_start)
        if (
            item_type == StudyPlanItem.ItemType.VARIANT
            and any(
                item.item_type == StudyPlanItem.ItemType.MOCK
                and item.due_date
                and item.due_date >= schedule_start
                and _week_index(item.due_date, schedule_start) == week
                for item in existing_checkpoints
            )
        ):
            continue
        StudyPlanItem.objects.create(
            plan=plan,
            item_type=item_type,
            order=order,
            week_index=week,
            due_date=due_date,
            origin=StudyPlanItem.Origin.PLAN,
        )
        order += 1
        checkpoint_hours[week] = checkpoint_hours.get(week, 0.0) + cost
        used_by_day[due_date] = used_by_day.get(due_date, 0.0) + cost
    existing_reviews = list(
        plan.items.exclude(status=StudyPlanItem.Status.DONE)
        .filter(item_type=StudyPlanItem.ItemType.REVIEW, node__isnull=False)
        .select_related("node")
    )
    scheduled_review_dates: dict[int, set[date]] = {}
    review_masteries = list(
        SkillMastery.objects.filter(student=student)
        .filter(node__is_embedded=False)
        .filter(
            models.Q(peak_mastery__gte=settings.MASTERY_THRESHOLD)
            | models.Q(status=SkillMastery.Status.DECAYED)
        )
        .select_related("node")
        .order_by("peak_at", "node_id")
    )
    review_caps: dict[int, float] = {}

    def phase_at(value: date):
        return phase_for_date(
            plan_start,
            student.exam_date,
            value,
            consolidation_weeks=settings.PLAN_CONSOLIDATION_WEEKS,
            exam_phase_weeks=settings.PLAN_EXAM_PHASE_WEEKS,
        )

    def share_at(value: date) -> float:
        return (
            review_week_share
            if phase_at(value).code == LEARNING
            else final_review_week_share
        )

    # Mistake reviews and topic reviews spend one repetition allowance.  The
    # backlog is allocated first because overdue cards must remain visible;
    # topic reviews then use only the rest of the same cap.
    from apps.practice.services import backlog_allocations

    if weeks_left is None:
        pending_learning_hours = sum(
            _node_cost_hours(node, masteries.get(node.id, 0.0), params)
            for node in nodes
            if not node.is_embedded
        )
        learning_share = max(1.0 - float(review_week_share), 0.1)
        allocation_weeks = max(
            1,
            ceil(pending_learning_hours / max(hours_per_week * learning_share, 0.1)) + 4,
        )
    else:
        allocation_weeks = weeks_left
    backlog_days = [
        day
        for week_index in range(allocation_weeks)
        for day in _week_days(schedule_start, week_index, student.exam_date)
    ]
    backlog_by_day = backlog_allocations(
        student, backlog_days, topic_hours_by_day={}
    )
    for day, allocation in backlog_by_day.items():
        hours = allocation["hours"]
        if not hours:
            continue
        week_index = _week_index(day, schedule_start)
        backlog_hours[week_index] = backlog_hours.get(week_index, 0.0) + hours
        used_by_day[day] = used_by_day.get(day, 0.0) + hours

    for item in existing_reviews:
        if item.due_date is None or item.due_date < schedule_start:
            continue
        week = _week_index(item.due_date, schedule_start)
        cost = review_cost_hours(item.node)
        base_cap = max(
            hours_per_week * share_at(item.due_date)
            - backlog_hours.get(week, 0.0),
            0.0,
        )
        review_caps[week] = max(review_caps.get(week, base_cap), base_cap, cost)
        review_hours[week] = review_hours.get(week, 0.0) + cost
        used_by_day[item.due_date] = used_by_day.get(item.due_date, 0.0) + cost
        scheduled_review_dates.setdefault(item.node_id, set()).add(item.due_date)

    def place_review(mastery, target_date: date) -> date | None:
        week = _week_index(target_date, schedule_start)
        target_week = week
        cost = review_cost_hours(mastery.node)
        while weeks_left is None or week < weeks_left:
            week_days = _week_days(schedule_start, week, student.exam_date)
            if not week_days:
                return None
            scheduled_due = target_date if week == target_week else week_days[0]
            if student.exam_date and scheduled_due >= student.exam_date:
                return None
            base_cap = max(
                hours_per_week * share_at(scheduled_due)
                - backlog_hours.get(week, 0.0),
                0.0,
            )
            used = review_hours.get(week, 0.0)
            cap = review_caps.get(week, max(base_cap, cost))
            if used + cost <= cap:
                review_caps.setdefault(week, cap)
                StudyPlanItem.objects.create(
                    plan=plan,
                    node=mastery.node,
                    item_type=StudyPlanItem.ItemType.REVIEW,
                    order=place_review.order,
                    week_index=week,
                    due_date=scheduled_due,
                    origin=StudyPlanItem.Origin.PLAN,
                )
                place_review.order += 1
                review_hours[week] = used + cost
                used_by_day[scheduled_due] = (
                    used_by_day.get(scheduled_due, 0.0) + cost
                )
                scheduled_review_dates.setdefault(mastery.node_id, set()).add(
                    scheduled_due
                )
                return scheduled_due
            week += 1
        return None

    place_review.order = order
    for mastery in review_masteries:
        if (mastery.node_id, StudyPlanItem.ItemType.REVIEW) in frozen_pairs:
            continue
        due = timezone.localdate(mastery.peak_at) + timedelta(
            days=mastery.retention_days
        )
        due = max(schedule_start, due)
        if student.exam_date and due >= student.exam_date:
            continue
        if due not in scheduled_review_dates.get(mastery.node_id, set()):
            place_review(mastery, due)

    final_window = phase_at(today).consolidation_starts_on
    if final_window is not None and student.exam_date:
        values = exam_values_for_nodes([mastery.node for mastery in review_masteries])
        pull_forward = [
            mastery
            for mastery in review_masteries
            if (mastery.node_id, StudyPlanItem.ItemType.REVIEW) not in frozen_pairs
            if not any(
                final_window <= due < student.exam_date
                for due in scheduled_review_dates.get(mastery.node_id, set())
            )
        ]
        pull_forward.sort(key=lambda mastery: (-values.get(mastery.node_id, 0.0), mastery.node_id))
        for mastery in pull_forward:
            place_review(mastery, max(final_window, schedule_start))

    order = place_review.order

    # Repack the backlog against the topic reviews that were just placed.
    # This makes the learning remainder exact instead of reserving the same
    # optimistic backlog amount on days where a topic review already uses it.
    topic_hours_by_day: dict[date, float] = {}
    for item in plan.items.exclude(status=StudyPlanItem.Status.DONE).filter(
        item_type=StudyPlanItem.ItemType.REVIEW,
        due_date__in=backlog_days,
        node__isnull=False,
    ).select_related("node"):
        topic_hours_by_day[item.due_date] = (
            topic_hours_by_day.get(item.due_date, 0.0) + review_cost_hours(item.node)
        )
    for day, allocation in backlog_by_day.items():
        used_by_day[day] = max(
            used_by_day.get(day, 0.0) - allocation["hours"], 0.0
        )
    backlog_hours = {}
    backlog_by_day = backlog_allocations(
        student,
        backlog_days,
        topic_hours_by_day=topic_hours_by_day,
    )
    for day, allocation in backlog_by_day.items():
        hours = allocation["hours"]
        if not hours:
            continue
        week_index = _week_index(day, schedule_start)
        backlog_hours[week_index] = backlog_hours.get(week_index, 0.0) + hours
        used_by_day[day] = used_by_day.get(day, 0.0) + hours

    week = 0
    unplanned = 0
    for node in nodes:
        if node.is_embedded:
            continue
        node_hours = _node_cost_hours(node, masteries.get(node.id, 0.0), params)
        while (
            checkpoint_hours.get(week, 0.0)
            + review_hours.get(week, 0.0)
            + backlog_hours.get(week, 0.0)
            + learning_hours.get(week, 0.0)
            > 0
            and checkpoint_hours.get(week, 0.0)
            + review_hours.get(week, 0.0)
            + backlog_hours.get(week, 0.0)
            + learning_hours.get(week, 0.0)
            + node_hours
            > hours_per_week
        ):
            week += 1
        if weeks_left is not None and week >= weeks_left:
            # Дальше экзамена планировать нечего: остаток честно не помещается.
            unplanned += 1
            continue
        days = _week_days(schedule_start, week, student.exam_date)
        if not days:
            unplanned += 1
            continue
        week_date = days[0]
        if phase_at(week_date).code == EXAM and masteries.get(node.id, 0.0) <= 0:
            unplanned += 1
            continue
        due, _fits_daily_budget = _pack_day(
            days, used_by_day, node_hours, daily_budget
        )
        if due is None:
            unplanned += 1
            continue
        for item_type in (StudyPlanItem.ItemType.LESSON, StudyPlanItem.ItemType.PRACTICE):
            if (node.id, item_type) in done_pairs:
                continue
            StudyPlanItem.objects.create(
                plan=plan, node=node, item_type=item_type,
                order=order, week_index=week, due_date=due,
            )
            order += 1
        learning_hours[week] = learning_hours.get(week, 0.0) + node_hours
        used_by_day[due] = used_by_day.get(due, 0.0) + node_hours
    if plan.unplanned_nodes != unplanned:
        plan.unplanned_nodes = unplanned
        plan.save(update_fields=["unplanned_nodes"])
    return order


def recommended_weekly_hours(student, exam_date=None) -> int | None:
    """Сколько часов в неделю нужно, чтобы пройти всё до экзамена.

    Считается по той же трудоёмкости тем, по которой раскладывается план:
    иначе совет разошёлся бы с расписанием. Без даты экзамена совета нет —
    успевать не к чему.
    """
    exam_date = exam_date or student.exam_date
    if exam_date is None:
        return None
    nodes, masteries, _weight_set, params = _pending_nodes_and_params(student)
    total_hours = sum(
        _node_cost_hours(node, masteries.get(node.id, 0.0), params)
        for node in nodes
    )
    weeks_left = max(1, ceil((exam_date - timezone.localdate()).days / 7))
    from apps.practice.services import (
        backlog_weekly_load,
        pending_backlog_hours,
        repetition_share,
    )

    today = timezone.localdate()
    days_left = max((exam_date - today).days, 0)
    backlog_hours = pending_backlog_hours(student, before=exam_date)
    backlog_hours += backlog_weekly_load(student, on_date=today)["weekly_hours"] * weeks_left
    if not total_hours and not backlog_hours:
        return 0
    base = max(1, ceil((total_hours + backlog_hours) / weeks_left))
    share_units = sum(
        repetition_share(student, today + timedelta(days=offset)) / 7.0
        for offset in range(days_left)
    )
    if backlog_hours and share_units:
        base = max(base, ceil(backlog_hours / share_units))
    return base


def _node_hours(node) -> float:
    """Часы на тему: собственная оценка узла, иначе дефолт по части экзамена."""
    hours = getattr(node, "effective_hours", None)
    if hours:
        return float(hours)
    return float(
        settings.HOURS_PER_NODE_BY_PART.get(node.exam_part, settings.HOURS_PER_NODE)
    )


def _item_pair_set(items) -> set[tuple[int, str]]:
    return {
        (item.node_id, item.item_type)
        for item in items
        if item.node_id
    }


def _active_priority(item: StudyPlanItem) -> int:
    if item.origin == StudyPlanItem.Origin.URGENT:
        return 0
    if item.origin == StudyPlanItem.Origin.MANUAL or item.status == StudyPlanItem.Status.IN_PROGRESS:
        return 1
    return 2


def _renumber_plan_items(plan: StudyPlan) -> None:
    done_items = list(plan.items.filter(status=StudyPlanItem.Status.DONE).order_by("order"))
    active_items = list(plan.items.exclude(status=StudyPlanItem.Status.DONE))
    ordered_active = sorted(
        active_items,
        key=lambda item: (
            item.due_date is None,
            item.due_date or date.max,
            _active_priority(item),
            item.order,
        ),
    )
    changed = []
    for index, item in enumerate([*done_items, *ordered_active]):
        if item.order != index:
            item.order = index
            changed.append(item)
    if changed:
        StudyPlanItem.objects.bulk_update(changed, ["order"])


@transaction.atomic
def reprioritize_plan(
    student, *, event_reason: str = "reprioritized", force_event: bool = False
) -> StudyPlan | None:
    """Nightly rebuild of future weeks without disturbing the current week."""
    plan = get_active_plan(student)
    if plan is None:
        return None

    from .schedule import WEEK_START

    today = timezone.localdate()
    days_from_week_start = (today.weekday() - WEEK_START) % 7
    week_end = today + timedelta(days=6 - days_from_week_start)
    next_week_start = week_end + timedelta(days=1)
    frozen_items = list(
        plan.items.filter(
            status=StudyPlanItem.Status.PENDING,
            due_date__lte=week_end,
        )
    )
    frozen_pairs = _item_pair_set(frozen_items)

    before = list(
        plan.items.exclude(status=StudyPlanItem.Status.DONE)
        .order_by("order")
        .values_list("node_id", "item_type")
    )

    plan.items.filter(
        status=StudyPlanItem.Status.PENDING,
        origin=StudyPlanItem.Origin.PLAN,
    ).filter(
        models.Q(due_date__gt=week_end) | models.Q(due_date__isnull=True)
    ).delete()
    kept_pairs = _item_pair_set(plan.items.all())
    trajectory = plan.trajectory
    highest_order = plan.items.aggregate(value=models.Max("order"))["value"]
    _fill_plan_items(
        student,
        plan,
        trajectory,
        done_pairs=kept_pairs,
        frozen_pairs=frozen_pairs,
        schedule_start=next_week_start,
        order_start=(highest_order + 1 if highest_order is not None else 0),
    )

    after = list(
        plan.items.exclude(status=StudyPlanItem.Status.DONE)
        .order_by("order")
        .values_list("node_id", "item_type")
    )
    if force_event or before != after:
        from apps.events.models import Event
        from apps.events.services import log_event

        log_event(
            Event.Type.PLAN_REBUILT,
            student=student,
            plan_id=plan.id,
            reason=event_reason,
            is_major=False,
            items=len(after),
        )
    return plan


@transaction.atomic
def rebuild_unfinished_plan(
    student, *, reason: str, description: str, is_major: bool = False
) -> StudyPlan | None:
    """Пересобрать только незавершённую очередь и записать причину изменения."""
    if get_active_plan(student) is None:
        return None
    plan = reprioritize_plan(
        student, event_reason=reason, force_event=True
    )
    log_plan_change(
        student,
        reason=reason,
        description=description,
        is_major=is_major,
    )
    return plan


def get_active_plan(student) -> StudyPlan | None:
    return (
        StudyPlan.objects.filter(student=student, status=StudyPlan.Status.ACTIVE)
        .order_by("-created_at")
        .first()
    )


def reinsert_node(student, node, reason: str, description: str = "",
                  is_major: bool = False, in_days: int = 1) -> StudyPlanItem | None:
    """Return a topic to the active plan (frequent mistakes, poor mock, decay)."""
    if node.is_embedded:
        return None
    plan = get_active_plan(student)
    if plan is None:
        return None
    urgent_due = timezone.localdate() + timedelta(days=in_days)
    item = (
        plan.items.filter(
            node=node,
            status=StudyPlanItem.Status.PENDING,
            item_type=StudyPlanItem.ItemType.PRACTICE,
        )
        .order_by("order")
        .first()
    )
    if item is not None:
        item.origin = StudyPlanItem.Origin.URGENT
        if item.due_date is None or urgent_due < item.due_date:
            item.due_date = urgent_due
        item.save(update_fields=["origin", "due_date"])
    else:
        # Возвращённая тема — самое срочное, что есть в плане: её срок «завтра».
        # Раньше она получала последний порядковый номер и уезжала в конец
        # списка, то есть срок и порядок противоречили друг другу.
        first_pending = (
            plan.items.filter(status=StudyPlanItem.Status.PENDING)
            .order_by("order")
            .values_list("order", flat=True)
            .first()
        )
        order = (first_pending if first_pending is not None else 0)
        plan.items.filter(
            status=StudyPlanItem.Status.PENDING, order__gte=order
        ).update(order=models.F("order") + 1)
        item = StudyPlanItem.objects.create(
            plan=plan, node=node, item_type=StudyPlanItem.ItemType.PRACTICE,
            order=order, due_date=urgent_due, origin=StudyPlanItem.Origin.URGENT,
        )
    log_plan_change(
        student, reason=reason, description=description, is_major=is_major, node=node
    )
    return item


def log_plan_change(student, reason: str, description: str = "",
                    is_major: bool = False, node=None) -> PlanChangeLog | None:
    """Записать изменение плана без повторного шума.

    `reinsert_node` вызывается на каждой ошибке ученика, поэтому запись с той
    же причиной и тем же узлом переиспользуется в пределах
    `PLAN_CHANGE_LOG_DEDUP_HOURS`. Мажорные изменения не дедуплицируются: их
    подтверждает ученик, и каждое должно дойти до него.
    """
    plan = get_active_plan(student)
    if plan is None:
        return None

    if not is_major:
        cutoff = timezone.now() - timedelta(hours=settings.PLAN_CHANGE_LOG_DEDUP_HOURS)
        existing = (
            PlanChangeLog.objects.filter(
                plan=plan, node=node, reason=reason, is_major=False, created_at__gt=cutoff
            )
            .order_by("-created_at")
            .first()
        )
        if existing is not None:
            return existing

    change = PlanChangeLog.objects.create(
        plan=plan, node=node, reason=reason, description=description, is_major=is_major
    )
    from apps.events.models import Event
    from apps.events.services import log_event

    log_event(
        Event.Type.PLAN_CHANGE_LOGGED,
        student=student,
        change_id=change.id,
        reason=reason,
        is_major=is_major,
    )
    return change


def rebuild_after_inactivity(student, idle_days: int) -> StudyPlan | None:
    """«Тебя не было N недель. Перестроил план под сжатое время.»

    Снижение прогноза показываем фактом, без упрёка. Пропускаем учеников
    без активного плана (диагностика ещё не пройдена).
    """
    from apps.progress.services import predict_score

    if get_active_plan(student) is None:
        return None
    plan = build_study_plan(student, reason=PlanChangeLog.Reason.INACTIVITY)
    predicted, _ = predict_score(student)
    weeks = max(1, round(idle_days / 7))
    log_plan_change(
        student,
        reason=PlanChangeLog.Reason.INACTIVITY,
        description=(
            f"Тебя не было {weeks} нед. Перестроил план под сжатое время. "
            f"При текущем темпе прогноз: {predicted}."
        ),
        is_major=True,
    )
    return plan


def _current_trajectory(student) -> Trajectory | None:
    plan = get_active_plan(student)
    if plan and plan.trajectory_id:
        return plan.trajectory
    latest = (
        TrajectoryTransition.objects.filter(student=student)
        .select_related("to_trajectory")
        .first()
    )
    return latest.to_trajectory if latest else None


def _select_trajectory(target_score: int) -> Trajectory:
    trajectories = list(Trajectory.objects.order_by("target_min"))
    if not trajectories:
        raise Trajectory.DoesNotExist("Именованные траектории ещё не настроены.")
    for trajectory in trajectories:
        if trajectory.target_min <= target_score <= trajectory.target_max:
            return trajectory
    if target_score > trajectories[-1].target_max:
        return trajectories[-1]
    return trajectories[0]


@transaction.atomic
def assign_trajectory(student, target_score: int) -> Trajectory:
    trajectory = _select_trajectory(target_score)
    current = _current_trajectory(student)
    if current and current.pk == trajectory.pk:
        plan = get_active_plan(student)
        if plan and plan.trajectory_id != trajectory.id:
            plan.trajectory = trajectory
            plan.save(update_fields=["trajectory"])
        return trajectory

    transition = TrajectoryTransition.objects.create(
        student=student,
        from_trajectory=current,
        to_trajectory=trajectory,
        reasons=["target_score"],
        recovery_actions=[],
    )
    plan = get_active_plan(student)
    if plan:
        plan.trajectory = trajectory
        plan.save(update_fields=["trajectory"])

    from apps.events.models import Event
    from apps.events.services import log_event

    log_event(
        Event.Type.TRAJECTORY_ASSIGNED,
        student=student,
        transition_id=transition.id,
        trajectory_id=trajectory.id,
        target_score=target_score,
    )
    return trajectory


@transaction.atomic
def change_target_score(student, target_score: int) -> dict:
    """Change a student's goal and rebuild only when its trajectory changes."""
    old_score = student.target_score
    old_trajectory = _current_trajectory(student)
    student.target_score = target_score
    student.save(update_fields=["target_score"])

    trajectory = assign_trajectory(student, target_score)
    trajectory_changed = (
        old_trajectory is None or old_trajectory.pk != trajectory.pk
    )
    plan = get_active_plan(student)
    if trajectory_changed:
        plan = build_study_plan(student, reason=PlanChangeLog.Reason.MANUAL)
        log_plan_change(
            student,
            reason=PlanChangeLog.Reason.MANUAL,
            description=(
                f"Целевой балл изменён на {target_score} — траектория {trajectory.title}"
            ),
            is_major=True,
        )

    from apps.events.models import Event
    from apps.events.services import log_event

    log_event(
        Event.Type.TARGET_SCORE_CHANGED,
        student=student,
        old=old_score,
        new=target_score,
        trajectory_id=trajectory.id,
    )
    return {
        "target_score": target_score,
        "trajectory": trajectory,
        "trajectory_changed": trajectory_changed,
        "plan": plan,
    }


def acknowledge_trajectory_transition(student, transition_id: int):
    transition = TrajectoryTransition.objects.get(pk=transition_id, student=student)
    transition.acknowledged = True
    transition.save(update_fields=["acknowledged"])
    return transition


@transaction.atomic
def complete_item(item: StudyPlanItem) -> StudyPlanItem:
    if item.status == StudyPlanItem.Status.DONE:
        return item
    item.status = StudyPlanItem.Status.DONE
    item.completed_at = timezone.now()
    item.save(update_fields=["status", "completed_at"])
    from apps.gamification.services import record_plan_item_activity

    record_plan_item_activity(item.plan.student)
    return item


class PlanItemMoveRefused(ValueError):
    """Перенос невозможен: дата в прошлом или за датой экзамена."""


@transaction.atomic
def move_item(item, new_date) -> StudyPlanItem:
    """Перенести пункт плана на другой день.

    Правила простые и объяснимые: назад в прошлое не переносим — это не
    планирование, а подделка истории; за дату экзамена тоже, иначе план
    обещает время, которого нет. Готовый пункт не двигаем: он уже сделан.
    """
    today = timezone.localdate()
    if item.status == StudyPlanItem.Status.DONE:
        raise PlanItemMoveRefused("Выполненный пункт не переносится.")
    if new_date < today:
        raise PlanItemMoveRefused("Нельзя перенести на прошедший день.")
    exam_date = item.plan.student.exam_date
    if exam_date and new_date > exam_date:
        raise PlanItemMoveRefused("Дата позже экзамена — план так не строят.")
    item.due_date = new_date
    item.week_index = _week_index(new_date, today)
    item.origin = StudyPlanItem.Origin.MANUAL
    item.save(update_fields=["due_date", "week_index", "origin"])
    item_title = item.node.title if item.node_id else {
        StudyPlanItem.ItemType.MOCK: "Пробник",
        StudyPlanItem.ItemType.VARIANT: "Вариант части 1",
    }.get(item.item_type, "Пункт плана")
    log_plan_change(
        item.plan.student,
        PlanChangeLog.Reason.MANUAL,
        f"«{item_title}» перенесено на {new_date.strftime('%d.%m')}.",
        node=item.node,
    )
    return item


@transaction.atomic
def carry_over_overdue(student, on_date=None) -> int:
    """Переложить короткий пропуск в остаток недели без лавины на сегодня."""
    if student.is_showcase:
        return 0
    plan = get_active_plan(student)
    if plan is None:
        return 0
    today = on_date or timezone.localdate()
    overdue_qs = plan.items.filter(
        status=StudyPlanItem.Status.PENDING, due_date__lt=today
    )
    if not overdue_qs.exists():
        return 0

    # Двухнедельный простой обслуживает отдельный сценарий с мажорной
    # карточкой. Не переносим его пункты за несколько часов до того, как
    # detect_inactivity пересоберёт весь план.
    inactivity_cutoff = timezone.now() - timedelta(
        days=settings.INACTIVITY_REBUILD_DAYS
    )
    if (
        plan.created_at < inactivity_cutoff
        and not student.attempts.filter(created_at__gte=inactivity_cutoff).exists()
    ):
        return 0

    from .schedule import WEEK_START

    days_from_week_start = (today.weekday() - WEEK_START) % 7
    week_end = today + timedelta(days=6 - days_from_week_start)
    items = list(
        plan.items.filter(
            status=StudyPlanItem.Status.PENDING,
            due_date__lte=week_end,
        )
        .select_related("node", "node__cluster")
        .order_by("order")
    )
    overdue_ids = {item.id for item in items if item.due_date < today}
    original_dates = {item.id: item.due_date for item in items}
    daily_budget = max(float(student.weekly_hours), 0.0) / 7.0
    masteries = mastery_map(student)
    params = _engine_params()

    def is_checkpoint(item: StudyPlanItem) -> bool:
        return item.item_type in (
            StudyPlanItem.ItemType.MOCK,
            StudyPlanItem.ItemType.VARIANT,
        )

    # Будущие чекпоинты сохраняют рассчитанные planner-ом даты и заранее
    # занимают бюджет своего дня. Просроченный чекпоинт переносится, но не
    # может быть снят с расписания.
    fixed = [
        item for item in items
        if is_checkpoint(item) and item.due_date >= today
    ]
    flexible = [item for item in items if item not in fixed]
    flexible.sort(
        key=lambda item: (
            _active_priority(item),
            item.id not in overdue_ids,
            item.order,
        )
    )
    used_by_day = {day: 0.0 for day in (
        today + timedelta(days=offset)
        for offset in range((week_end - today).days + 1)
    )}
    from apps.practice.services import backlog_allocations

    for day, allocation in backlog_allocations(student, used_by_day).items():
        used_by_day[day] += allocation["hours"]
    for item in fixed:
        used_by_day[item.due_date] += _plan_item_cost_hours(
            item, masteries, params
        )

    assigned: dict[int, date | None] = {item.id: item.due_date for item in fixed}
    days = list(used_by_day)
    grouped: dict[tuple[str, int], list[StudyPlanItem]] = {}
    for item in flexible:
        key = (
            ("node", item.node_id)
            if item.node_id
            and item.item_type
            in (StudyPlanItem.ItemType.LESSON, StudyPlanItem.ItemType.PRACTICE)
            else ("item", item.id)
        )
        grouped.setdefault(key, []).append(item)
    units = list(grouped.values())
    units.sort(
        key=lambda unit: (
            min(_active_priority(item) for item in unit),
            not any(item.id in overdue_ids for item in unit),
            min(item.order for item in unit),
        )
    )
    overflowed = False
    for unit in units:
        representative = unit[0]
        cost = _plan_item_cost_hours(representative, masteries, params)
        protected = any(
            item.origin in (
                StudyPlanItem.Origin.URGENT,
                StudyPlanItem.Origin.MANUAL,
            )
            or is_checkpoint(item)
            for item in unit
        )
        due, fits = _pack_day(days, used_by_day, cost, daily_budget)
        if (overflowed or not fits) and not protected:
            for item in unit:
                assigned[item.id] = None
            overflowed = True
            continue
        for item in unit:
            assigned[item.id] = due
        if due is not None:
            used_by_day[due] += cost

    changed = []
    for item in items:
        new_date = assigned.get(item.id)
        old_date = original_dates[item.id]
        if item.id in overdue_ids and (
            item.carried_from is None or old_date < item.carried_from
        ):
            item.carried_from = old_date
        if item.due_date != new_date:
            item.due_date = new_date
            if new_date is not None:
                item.week_index = _week_index(new_date, today)
        if item.due_date != old_date or (
            item.id in overdue_ids and item.carried_from == old_date
        ):
            changed.append(item)
    if changed:
        StudyPlanItem.objects.bulk_update(
            changed, ["due_date", "week_index", "carried_from"]
        )

    scheduled_overdue = sum(
        assigned.get(item_id) is not None for item_id in overdue_ids
    )
    returned_overdue = len(overdue_ids) - scheduled_overdue
    log_plan_change(
        student,
        reason=PlanChangeLog.Reason.CARRY_OVER,
        description=_carry_over_description(
            len(overdue_ids), scheduled_overdue, returned_overdue
        ),
    )
    return len(overdue_ids)


def _carry_over_description(total: int, scheduled: int, returned: int) -> str:
    missed = (
        f"Пропущен {total} пункт"
        if ru_plural(total, "one", "few", "many") == "one"
        else f"Пропущено {total} {ru_plural(total, 'пункт', 'пункта', 'пунктов')}"
    )
    if returned == 0:
        return f"{missed} — все расставил на эту неделю."
    return (
        f"{missed}: {scheduled} расставил на эту неделю, "
        f"{returned} {ru_plural(returned, 'вернётся', 'вернутся', 'вернутся')} "
        "в план следующих недель."
    )


def items_for_period(student, start, end):
    plan = get_active_plan(student)
    if plan is None:
        return StudyPlanItem.objects.none()
    return plan.items.filter(due_date__gte=start, due_date__lte=end).select_related("node")


def autocomplete_items_for_node(student, node) -> list[StudyPlanItem]:
    """Закрыть пункты плана, которые ученик уже фактически выполнил.

    План — обещание сервиса, а не ручной чек-лист: если ученик решил задачу
    темы, пункт «пройти урок» закрывается сам, а «практика» — когда тема
    освоена до порога. Иначе выполненная работа висит невыполненной, а квесты
    и карточка плана врут.
    """
    plan = get_active_plan(student)
    if plan is None or node is None:
        return []

    from apps.knowledge.models import SkillMastery

    mastery = (
        SkillMastery.objects.filter(student=student, node=node)
        .values_list("mastery", flat=True)
        .first()
        or 0.0
    )
    finished_types = [StudyPlanItem.ItemType.LESSON]
    if mastery >= settings.MASTERY_THRESHOLD:
        finished_types.append(StudyPlanItem.ItemType.PRACTICE)

    pending = plan.items.filter(
        node=node, item_type__in=finished_types
    ).exclude(status=StudyPlanItem.Status.DONE)
    return [complete_item(item) for item in pending]


def autocomplete_review_items(student, node) -> list[StudyPlanItem]:
    """Закрыть ближайший пункт отработки после успешного повтора по теме."""
    plan = get_active_plan(student)
    if plan is None or node is None:
        return []
    pending = plan.items.filter(
        node=node, item_type=StudyPlanItem.ItemType.REVIEW
    ).exclude(status=StudyPlanItem.Status.DONE).order_by("due_date", "order")
    item = pending.first()
    return [complete_item(item)] if item else []


def autocomplete_checkpoint_item(student, item_type: str) -> list[StudyPlanItem]:
    """Close the nearest pending mock or timed-variant checkpoint."""
    plan = get_active_plan(student)
    if plan is None or item_type not in {
        StudyPlanItem.ItemType.MOCK,
        StudyPlanItem.ItemType.VARIANT,
    }:
        return []
    item = (
        plan.items.filter(item_type=item_type)
        .exclude(status=StudyPlanItem.Status.DONE)
        .order_by("due_date", "order")
        .first()
    )
    return [complete_item(item)] if item else []
