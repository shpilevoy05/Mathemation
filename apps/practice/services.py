"""Attempt processing: mastery update, mistake backlog, spaced repetition."""
from datetime import date, datetime, time, timedelta
from math import ceil

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.content.models import Assignment
from apps.engine.decay import next_intervals
from apps.engine.dto import EngineParams
from apps.knowledge.services import update_mastery
from apps.planning.models import PlanChangeLog
from apps.planning.services import reinsert_node

from .models import Attempt, MistakeBacklogItem, ReviewSchedule


def backlog_task_cost_hours(assignment: Assignment) -> float:
    """Return the methodist time norm for one backlog task, in hours."""
    if assignment.exam_part == Assignment.Part.PART2:
        return float(settings.PLAN_REVIEW_PART2_HOURS)

    from apps.diagnostics.entry_set import TIME_NORMS, ege_number

    number = None
    if assignment.source_ref:
        try:
            number = ege_number(assignment.source_ref)
        except ValueError:
            pass
    if number is None:
        tag = (
            assignment.skill_tags.select_related("node")
            .order_by("-weight", "node__order", "node_id")
            .first()
        )
        numbers = tag.node.ege_task_numbers if tag else []
        number = numbers[0] if numbers else None
    return float(TIME_NORMS.get(number, 5)) / 60.0


def repetition_share(student, day: date) -> float:
    """Phase-aware share of the daily budget available to all repetitions."""
    from apps.planning.phases import LEARNING, phase_for_date
    from apps.planning.services import preparation_start

    phase = phase_for_date(
        preparation_start(student, day),
        student.exam_date,
        day,
        consolidation_weeks=settings.PLAN_CONSOLIDATION_WEEKS,
        exam_phase_weeks=settings.PLAN_EXAM_PHASE_WEEKS,
    )
    return float(
        settings.PLAN_REVIEW_WEEK_SHARE
        if phase.code == LEARNING
        else settings.PLAN_REVIEW_FINAL_SHARE
    )


def repetition_budget_hours(student, day: date, *, weekly_hours=None) -> float:
    weekly_hours = student.weekly_hours if weekly_hours is None else weekly_hours
    return max(float(weekly_hours), 0.0) / 7.0 * repetition_share(student, day)


def topic_review_hours(student, day: date) -> float:
    from apps.planning.models import StudyPlanItem
    from apps.planning.services import get_active_plan, review_cost_hours

    plan = get_active_plan(student)
    if plan is None:
        return 0.0
    return sum(
        review_cost_hours(item.node)
        for item in plan.items.filter(
            item_type=StudyPlanItem.ItemType.REVIEW,
            status__in=(
                StudyPlanItem.Status.PENDING,
                StudyPlanItem.Status.IN_PROGRESS,
            ),
            due_date=day,
            node__isnull=False,
        ).select_related("node")
    )


def _ordered_pending_reviews(student, through: date):
    return list(
        due_reviews(student, on_date=through).order_by(
            "due_date",
            "-backlog_item__error_count",
            "backlog_item__created_at",
            "pk",
        )
    )


def _take_backlog_reviews(reviews, available_hours: float) -> tuple[list, float]:
    """Take an ordered prefix that fits, with the product minimum of two."""
    selected = []
    used = 0.0
    for review in reviews:
        assignment = review.assignment or review.backlog_item.assignment
        cost = backlog_task_cost_hours(assignment)
        if len(selected) >= 2 and used + cost > available_hours + 1e-9:
            break
        selected.append(review)
        used += cost
    return selected, used


def backlog_weekly_load(student, *, on_date=None) -> dict:
    """Estimate future review arrivals from distinct wrong tasks in 14 days."""
    on_date = on_date or timezone.localdate()
    cutoff = timezone.make_aware(
        datetime.combine(on_date - timedelta(days=13), time.min)
    )
    assignment_ids = list(
        Attempt.objects.filter(
            student=student,
            is_correct=False,
            created_at__gte=cutoff,
        )
        .exclude(context=Attempt.Context.DIAGNOSTIC)
        .values_list("assignment_id", flat=True)
        .distinct()
    )
    assignments = list(Assignment.objects.filter(pk__in=assignment_ids))
    average_cost = (
        sum(backlog_task_cost_hours(assignment) for assignment in assignments)
        / len(assignments)
        if assignments
        else 5.0 / 60.0
    )
    cards_per_week = len(assignments) / 2.0
    weekly_hours = (
        cards_per_week * len(settings.REVIEW_INTERVALS_DAYS) * average_cost
    )
    return {
        "new_cards_14d": len(assignments),
        "new_cards_per_week": cards_per_week,
        "average_task_hours": average_cost,
        "weekly_hours": weekly_hours,
    }


def pending_backlog_hours(student, *, before: date | None = None) -> float:
    reviews = ReviewSchedule.objects.filter(
        backlog_item__student=student,
        backlog_item__status__in=MistakeBacklogItem.active_statuses(),
        status=ReviewSchedule.Status.PENDING,
    ).select_related("assignment", "backlog_item__assignment")
    if before is not None:
        reviews = reviews.filter(due_date__lt=before)
    return sum(
        backlog_task_cost_hours(review.assignment or review.backlog_item.assignment)
        for review in reviews
    )


def backlog_allocations(
    student,
    days,
    *,
    topic_hours_by_day=None,
    weekly_hours=None,
    include_expected=True,
) -> dict[date, dict]:
    """Allocate pending reviews once across days; used by plan and calendar."""
    days = sorted(set(days))
    if not days:
        return {}
    if topic_hours_by_day is None:
        topic_hours_by_day = {
            day: topic_review_hours(student, day)
            for day in days
        }
    pending = list(
        ReviewSchedule.objects.filter(
            backlog_item__student=student,
            backlog_item__status__in=MistakeBacklogItem.active_statuses(),
            status=ReviewSchedule.Status.PENDING,
            due_date__lte=days[-1],
        )
        .select_related("assignment", "backlog_item__assignment", "backlog_item__node")
        .order_by(
            "due_date",
            "-backlog_item__error_count",
            "backlog_item__created_at",
            "pk",
        )
    )
    expected_per_day = backlog_weekly_load(student)["weekly_hours"] / 7.0
    today = timezone.localdate()
    allocated_ids = set()
    result = {}
    for day in days:
        eligible = [
            review for review in pending
            if review.pk not in allocated_ids and review.due_date <= day
        ]
        budget = repetition_budget_hours(student, day, weekly_hours=weekly_hours)
        available = max(budget - float(topic_hours_by_day.get(day, 0.0)), 0.0)
        selected, actual_hours = _take_backlog_reviews(eligible, available)
        allocated_ids.update(review.pk for review in selected)
        expected_hours = 0.0
        if include_expected and day > today:
            expected_hours = min(
                expected_per_day,
                max(available - actual_hours, 0.0),
            )
        result[day] = {
            "reviews": selected,
            "actual_hours": actual_hours,
            "expected_hours": expected_hours,
            "hours": actual_hours + expected_hours,
        }
    return result


def _waiting_days_estimate(
    student,
    reviews,
    day: date,
    *,
    weekly_hours=None,
) -> int | None:
    remaining = list(reviews)
    if not remaining:
        return None
    days = 0
    while remaining:
        days += 1
        candidate_day = day + timedelta(days=days)
        available = max(
            repetition_budget_hours(student, candidate_day, weekly_hours=weekly_hours)
            - topic_review_hours(student, candidate_day),
            0.0,
        )
        selected, _hours = _take_backlog_reviews(remaining, available)
        selected_ids = {review.pk for review in selected}
        remaining = [review for review in remaining if review.pk not in selected_ids]
    return days


def daily_backlog(student, day=None, *, weekly_hours=None) -> dict:
    """Today's offered backlog queue under the shared repetition budget."""
    day = day or timezone.localdate()
    reviews = _ordered_pending_reviews(student, day)
    available = max(
        repetition_budget_hours(student, day, weekly_hours=weekly_hours)
        - topic_review_hours(student, day),
        0.0,
    )
    selected, hours = _take_backlog_reviews(reviews, available)
    selected_ids = {review.pk for review in selected}
    waiting = [review for review in reviews if review.pk not in selected_ids]
    return {
        "today": selected,
        "today_hours": hours,
        "waiting_count": len(waiting),
        "waiting_days_estimate": _waiting_days_estimate(
            student, waiting, day, weekly_hours=weekly_hours
        ),
    }


def backlog_state(student, day=None) -> dict:
    day = day or timezone.localdate()
    queue = daily_backlog(student, day)
    days = queue["waiting_days_estimate"]
    if days is not None and days > 7:
        status = "piling"
        extra_hours = next(
            (
                extra
                for extra in range(1, 5)
                if (daily_backlog(
                    student,
                    day,
                    weekly_hours=student.weekly_hours + extra,
                )["waiting_days_estimate"] or 0) <= 7
            ),
            None,
        )
    else:
        new_cards = MistakeBacklogItem.objects.filter(
            student=student,
            created_at__date__gte=day - timedelta(days=6),
        ).exists()
        status = "light" if not new_cards and not queue["today"] and not queue["waiting_count"] else "calm"
        extra_hours = None
    return {
        "today": len(queue["today"]),
        "waiting": queue["waiting_count"],
        "days_to_clear": days,
        "status": status,
        "extra_hours_hint": extra_hours,
    }


def _engine_params() -> EngineParams:
    return EngineParams(
        mastery_threshold=settings.MASTERY_THRESHOLD,
        decay_grace_days=settings.DECAY_GRACE_DAYS,
        decay_rate_per_day=settings.DECAY_RATE_PER_DAY,
        max_primary_score=settings.MAX_PRIMARY_SCORE,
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
    )


class AnswerNotUnderstood(ValueError):
    """Ответ не разобран: описку нельзя записывать ученику в незнание темы."""


@transaction.atomic
def submit_attempt(student, assignment: Assignment, answer: str, context: str,
                   diagnostic_result=None, mock_result=None, *, strict: bool = True) -> Attempt:
    """Create an attempt; auto-check part 1, leave part 2 for expert review.

    Попытка привязывается к версии задания: после правки условия видно, что
    именно решал ученик.
    """
    from apps.content.services import current_version
    from apps.accounts.models import StudentProfile
    StudentProfile.objects.select_for_update().get(pk=student.pk)
    version = current_version(assignment)

    is_correct = None
    if assignment.exam_part == Assignment.Part.PART1:
        is_correct = assignment.check_answer(answer)
        if is_correct is None:
            # Запись не разобрана: это не ошибка решения. В занятии просим
            # переписать — иначе освоение темы падало бы за пропущенную скобку.
            if strict:
                raise AnswerNotUnderstood(
                    "Не понял запись ответа. Проверьте скобки и обозначения — "
                    "например: π/6 + 2πk; 5π/6 + 2πk"
                )
            # На диагностике и пробнике переспросить некого: работа сдаётся
            # целиком, и нечитаемый ответ засчитывается как неверный — так же,
            # как на экзамене. Сам текст остаётся в попытке для разбора.
            is_correct = False

    previous = Attempt.objects.filter(student=student, assignment_version=version).exclude(context=Attempt.Context.ARENA)
    # Repeating a known correct answer is not new learning evidence. Repeated
    # mistakes still matter: their count drives the remediation threshold.
    repeated = is_correct is True and previous.filter(is_correct=True).exists()
    reward_eligible = not previous.filter(is_correct=is_correct).exists()
    # Assessments remain independent measurements; repeated lesson submissions
    # stay in history without being additional evidence or additional rewards.
    count_evidence = context in (
        Attempt.Context.MOCK, Attempt.Context.DIAGNOSTIC, Attempt.Context.REVIEW
    ) or not repeated
    attempt = Attempt.objects.create(
        student=student, assignment=assignment,
        assignment_version=version, context=context,
        submitted_answer=answer.strip(), is_correct=is_correct,
        diagnostic_result=diagnostic_result, mock_result=mock_result,
    )
    from apps.events.models import Event
    from apps.events.services import log_event

    if is_correct:
        # Домашка закрывается сама, как только решены все её задачи.
        from apps.content.services import close_completed_homework

        close_completed_homework(attempt)

    node_ids = list(assignment.skill_tags.values_list("node_id", flat=True))
    log_event(
        Event.Type.ATTEMPT_SUBMITTED,
        student=student,
        assignment_id=assignment.id,
        node_ids=node_ids,
        context=context,
        is_correct=is_correct,
        submitted_answer=answer,
    )
    if is_correct is not None and count_evidence:
        process_attempt_result(
            attempt,
            register_backlog=context not in (
                Attempt.Context.REVIEW,
                Attempt.Context.DIAGNOSTIC,
            ),
        )
    elif is_correct:
        # A duplicate correct submission is not fresh evidence, but it can
        # reconcile a plan item after an independent mastery update.
        from apps.planning.services import autocomplete_items_for_node, autocomplete_review_items
        for tag in assignment.skill_tags.select_related("node"):
            autocomplete_items_for_node(student, tag.node)
            autocomplete_review_items(student, tag.node)
    from apps.gamification.services import record_attempt_activity

    if reward_eligible and context != Attempt.Context.REVIEW:
        record_attempt_activity(student, is_correct)
    return attempt


def process_attempt_result(attempt: Attempt, *, register_backlog: bool = True) -> None:
    """Update mastery for tagged nodes; on mistakes feed the backlog.

    Also called by expert review once a part-2 verdict arrives.
    """
    from apps.planning.services import autocomplete_items_for_node, autocomplete_review_items

    tags = list(attempt.assignment.skill_tags.select_related("node"))
    for tag in tags:
        update_mastery(attempt.student, tag.node, bool(attempt.is_correct), tag.weight)
        if attempt.is_correct is not False:
            # Верная задача закрывает соответствующие пункты плана сама:
            # ученик уже сделал работу, отмечать её руками незачем.
            autocomplete_review_items(attempt.student, tag.node)
            autocomplete_items_for_node(attempt.student, tag.node)
    if attempt.is_correct is False and register_backlog and tags:
        register_mistake(
            attempt.student,
            attempt.assignment,
            affected_nodes=[tag.node for tag in tags],
        )


def primary_skill(assignment):
    """Return the task's primary skill with a stable tie-break."""
    tag = (
        assignment.skill_tags.select_related("node")
        .order_by("-weight", "node__order", "node_id")
        .first()
    )
    return tag.node if tag else None


def register_mistake(
    student,
    assignment,
    node=None,
    error_type: str = MistakeBacklogItem.ErrorType.UNKNOWN,
    *,
    affected_nodes=None,
    increment_existing: bool = True,
) -> MistakeBacklogItem:
    primary_node = primary_skill(assignment)
    if primary_node is None:
        fallback_nodes = list(affected_nodes or ([node] if node is not None else []))
        if not fallback_nodes:
            raise ValueError("Нельзя создать карточку ошибки для задачи без навыка.")
        primary_node = min(fallback_nodes, key=lambda candidate: (candidate.order, candidate.pk))
    item = (
        MistakeBacklogItem.objects
        .select_for_update()
        .filter(
            student=student,
            assignment=assignment,
            status__in=MistakeBacklogItem.active_statuses(),
        )
        .first()
    )
    if item:
        update_fields = []
        if increment_existing:
            item.error_count += 1
            update_fields.append("error_count")
        if error_type in MistakeBacklogItem.ErrorType.values and (
            error_type != MistakeBacklogItem.ErrorType.UNKNOWN
        ):
            item.error_type = error_type
            update_fields.append("error_type")
        if update_fields:
            item.save(update_fields=update_fields)
    else:
        item = MistakeBacklogItem.objects.create(
            student=student, assignment=assignment, node=primary_node,
            status=MistakeBacklogItem.Status.IN_REVIEW,
            error_type=error_type,
        )
        schedule_reviews(item)

    nodes = affected_nodes if affected_nodes is not None else [node or primary_node]
    for affected_node in {candidate.pk: candidate for candidate in nodes}.values():
        _maybe_reinsert_topic(student, affected_node)
    return item


def schedule_reviews(item: MistakeBacklogItem) -> list[ReviewSchedule]:
    """Create the unchanged base ladder for a new mistake."""
    return _create_review_schedule(item, settings.REVIEW_INTERVALS_DAYS)


def _create_review_schedule(
    item: MistakeBacklogItem, intervals: list[int] | tuple[int, ...]
) -> list[ReviewSchedule]:
    today = timezone.localdate()
    reviews = []
    for index, days in enumerate(intervals):
        reviews.append(
            ReviewSchedule.objects.create(
                backlog_item=item,
                assignment=None if index == 0 else _similar_assignment(item),
                interval_days=days,
                due_date=today + timedelta(days=days),
            )
        )
    return reviews


def _assignment_family(assignment) -> tuple[str, str]:
    source_prefix = ""
    if assignment.source_ref and "-" in assignment.source_ref:
        source_prefix = assignment.source_ref.split("-", 1)[0] + "-"
    title = " ".join(assignment.title.split()).strip()
    title_family = title.rstrip("0123456789 .№-").strip()
    return source_prefix, title_family


def _similar_assignment(item):
    """Choose a visible sibling deterministically, without exposing answers."""
    from apps.content.visibility import visible_assignments

    cutoff = timezone.now() - timedelta(days=30)
    correctly_answered = Attempt.objects.filter(
        student=item.student,
        is_correct=True,
        created_at__gte=cutoff,
    ).values_list("assignment_id", flat=True)
    candidates = list(
        visible_assignments()
        .filter(exam_part=Assignment.Part.PART1, skill_tags__node=item.node)
        .exclude(pk=item.assignment_id)
        .exclude(pk__in=correctly_answered)
        .distinct()
    )
    source_prefix, title_family = _assignment_family(item.assignment)

    def family_rank(candidate):
        same_source = bool(source_prefix and candidate.source_ref.startswith(source_prefix))
        same_title = bool(
            title_family and " ".join(candidate.title.split()).startswith(title_family)
        )
        return 0 if same_source or same_title else 1

    return min(
        candidates,
        key=lambda candidate: (
            family_rank(candidate),
            abs(candidate.difficulty - item.assignment.difficulty),
            candidate.pk,
        ),
        default=None,
    )


def _maybe_reinsert_topic(student, node) -> None:
    """Frequent mistakes on a node send the topic back into the plan."""
    open_errors = sum(
        MistakeBacklogItem.objects
        .filter(
            student=student,
            assignment__skill_tags__node=node,
            status__in=MistakeBacklogItem.active_statuses(),
        )
        .values_list("error_count", flat=True)
    )
    if open_errors >= settings.FREQUENT_MISTAKE_THRESHOLD:
        reinsert_node(
            student, node,
            reason=PlanChangeLog.Reason.FREQUENT_MISTAKES,
            description=f"Частые ошибки по навыку «{node.title}» ({open_errors} открытых).",
        )


@transaction.atomic
def complete_review(review: ReviewSchedule, success: bool) -> ReviewSchedule:
    review = ReviewSchedule.objects.select_for_update().select_related("backlog_item").get(pk=review.pk)
    if review.status != ReviewSchedule.Status.PENDING:
        return review
    review.status = ReviewSchedule.Status.COMPLETED
    review.save(update_fields=["status"])
    item = review.backlog_item
    if not success:
        # Failed a repetition: reset remaining schedule from today.
        item.reviews.filter(status=ReviewSchedule.Status.PENDING).update(
            status=ReviewSchedule.Status.CANCELLED
        )
        item.error_count += 1
        item.save(update_fields=["error_count"])
        _create_review_schedule(
            item, next_intervals(item.error_count, 0, _engine_params())
        )
    else:
        next_pending = item.reviews.filter(
            status=ReviewSchedule.Status.PENDING
        ).order_by("due_date", "id").first()
        if next_pending:
            params = _engine_params()
            stretched = min(
                max(
                    int(round(next_pending.interval_days * params.review_ease)),
                    params.min_review_interval_days,
                ),
                params.max_review_interval_days,
            )
            next_pending.interval_days = stretched
            next_pending.due_date = timezone.localdate() + timedelta(days=stretched)
            next_pending.save(update_fields=["interval_days", "due_date"])
        else:
            item.status = MistakeBacklogItem.Status.RESOLVED
            item.resolved_at = timezone.now()
            item.save(update_fields=["status", "resolved_at"])
    from apps.events.models import Event
    from apps.events.services import log_event

    log_event(
        Event.Type.REVIEW_COMPLETED,
        student=item.student,
        backlog_item_id=item.id,
        interval_days=review.interval_days,
        success=success,
    )
    from apps.gamification.services import record_review_activity

    record_review_activity(item.student)
    if success:
        # Успешный повтор закрывает пункт «отработка» в плане.
        from apps.planning.services import autocomplete_review_items

        autocomplete_review_items(item.student, item.node)
    return review


def practice_queue(student, node) -> dict:
    """Задачи для занятия по узлу: перед новой темой подмешиваем 1-2 задачи
    на старые слабые места (просроченные повторы с других узлов)."""
    warmup = [
        r.assignment or r.backlog_item.assignment
        for r in daily_backlog(student)["today"]
        if r.backlog_item.node_id != node.id
    ]
    warmup = warmup[:2]
    from apps.content.visibility import visible_assignments
    new_tasks = list(visible_assignments().filter(skill_tags__node=node).distinct())
    return {"warmup": warmup, "new": new_tasks}


def due_review_presentations(student, on_date=None, *, reviews=None) -> list[dict]:
    """Template-safe review rows using the scheduled sibling assignment."""
    rows = []
    if reviews is None:
        reviews = daily_backlog(student, on_date)["today"]
    for review in reviews:
        assignment = review.assignment or review.backlog_item.assignment
        rows.append({
            "id": review.id,
            "due_date": review.due_date,
            "interval_days": review.interval_days,
            "backlog_item": {
                "assignment": assignment,
                "node": review.backlog_item.node,
            },
        })
    return rows


def due_reviews(student, on_date=None):
    on_date = on_date or timezone.localdate()
    return (
        ReviewSchedule.objects
        .filter(
            backlog_item__student=student,
            backlog_item__status__in=MistakeBacklogItem.active_statuses(),
            status=ReviewSchedule.Status.PENDING,
            due_date__lte=on_date,
            backlog_item__assignment__exam_part=Assignment.Part.PART1,
        )
        .select_related("assignment", "backlog_item__assignment", "backlog_item__node")
        .order_by(
            "due_date",
            "-backlog_item__error_count",
            "backlog_item__created_at",
            "pk",
        )
    )
