"""Read-side composition for the server-rendered student cabinet."""

from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone

from apps.ai_mentor.models import AiHintMessage, AiHintSession
from apps.ai_mentor.services import mentor_available
from apps.content.materials import published_learning_materials
from apps.content.services import published_lessons
from apps.content.models import Assignment, Lesson, TheoryBlock
from apps.expert_review.models import ExpertReviewRequest
from apps.expert_review.permissions import can_finish_review
from apps.gamification.services import (
    gamification_snapshot,
    next_streak_badge,
    streak_badges,
    streak_unit,
)
from apps.knowledge.models import KnowledgeDependency, KnowledgeNode, TopicCluster
from apps.knowledge.services import apply_decay, node_states
from apps.mocks.models import MockExam, MockExamResult
from apps.planning.models import PlanChangeLog, StudyPlanItem, TrajectoryTransition
from apps.planning.services import get_active_plan, items_for_period, plan_phase
from apps.practice.models import Attempt, MistakeBacklogItem
from apps.practice.services import (
    backlog_state,
    daily_backlog,
    due_review_presentations,
    practice_queue,
)
from apps.progress.models import ProgressSnapshot
from apps.progress.services import ceiling_forecast

from .labels import ERROR_TYPE_LABELS


def _published_lessons_prefetch(lookup: str = "nodes__lessons", *related: str) -> Prefetch:
    """Prefetch уроков, отфильтрованный по публикации.

    Черновик методиста не должен появляться у ученика на дорожке или в карте
    навыков как пустая точка.
    """
    queryset = published_lessons()
    if related:
        queryset = queryset.prefetch_related(*related)
    return Prefetch(lookup, queryset=queryset)


def expert_queue_context(user):
    """Compose the expert queue, SLA metrics and recent mentor escalations."""
    now = timezone.now()
    pending = [
        review
        for review in (
            ExpertReviewRequest.objects.filter(
                status=ExpertReviewRequest.Status.SUBMITTED,
                student__is_showcase=False,
            ).select_related("student__user", "assignment", "mock_result")
        )
        if can_finish_review(user, review)
    ]
    for review in pending:
        review.sla_deadline = review.created_at + timedelta(hours=review.sla_hours)
        review.is_overdue = review.sla_deadline < now
        review.sla_hours_left = (review.sla_deadline - now).total_seconds() / 3600
        review.sla_tone = (
            "danger" if review.is_overdue else
            "warning" if review.sla_hours_left < 12 else "success"
        )
        review.age_hours = max(0, int((now - review.created_at).total_seconds() // 3600))
    pending.sort(key=lambda item: (not item.is_overdue, item.sla_deadline))

    escalations = list(
        AiHintSession.objects.filter(
            escalated_to_expert=True,
            student__is_showcase=False,
            created_at__gte=now - timedelta(days=14),
        )
        .select_related("student__user", "assignment")
        .prefetch_related("messages")
        .order_by("-created_at")
    )
    return {
        "pending_reviews": pending,
        "pending_count": len(pending),
        "overdue_count": sum(item.is_overdue for item in pending),
        "reviewed_last_7d": ExpertReviewRequest.objects.filter(
            reviewed_at__gte=now - timedelta(days=7),
            student__is_showcase=False,
        ).count(),
        "escalations": escalations,
    }


def expert_review_context(user, review_id):
    """Prepare one submitted review and all choices used by the verdict form."""
    review = get_object_or_404(
        ExpertReviewRequest.objects.select_related("student__user", "assignment")
        .prefetch_related("assignment__skill_tags__node__cluster"),
        pk=review_id,
        status=ExpertReviewRequest.Status.SUBMITTED,
    )
    if not can_finish_review(user, review):
        from django.http import Http404

        raise Http404
    primary_nodes = [tag.node for tag in review.assignment.skill_tags.all()]
    primary_ids = {node.id for node in primary_nodes}
    cluster_ids = {node.cluster_id for node in primary_nodes}
    other_nodes = KnowledgeNode.objects.filter(cluster_id__in=cluster_ids).exclude(
        pk__in=primary_ids
    )
    suffix = Path(review.solution_file.name).suffix.lower()
    from apps.expert_review.evidence import canonical_path

    path = canonical_path(review.assignment)
    return {
        "review": review,
        # Чек-лист шагов эталонного пути: балл говорит «сколько потеряно»,
        # отметки — «где именно». Без пути форма остаётся прежней.
        "solution_path": path,
        "solution_steps": list(path.steps.all()) if path else [],
        "criteria": range(1, review.assignment.max_score + 1),
        "error_types": [
            {"value": value, "label": ERROR_TYPE_LABELS[value]}
            for value in MistakeBacklogItem.ErrorType.values
            if value != MistakeBacklogItem.ErrorType.UNKNOWN
        ],
        "primary_nodes": primary_nodes,
        "other_nodes": other_nodes,
        "solution_is_image": suffix in {".jpg", ".jpeg", ".png", ".webp"},
    }


def methodist_context():
    """Compose content health counters and a cluster-oriented graph read model."""
    assignments_without_solution = list(
        Assignment.objects.filter(reference_solution="").order_by("title")
    )
    lessons_without_content = list(
        Lesson.objects.annotate(theory_count=Count("theory_blocks"))
        .filter(theory_count=0, video_url="")
        .order_by("title")
    )
    # Папки в дыры контента не идут: задач у них не бывает по определению, и в
    # списке «нечем закрыть» они были бы вечным шумом.
    nodes_without_assignments = list(
        KnowledgeNode.objects.exclude(node_type=KnowledgeNode.NodeType.GROUP)
        .annotate(assignment_count=Count("assignments", distinct=True))
        .filter(assignment_count=0)
        .order_by("cluster__order", "order")
    )

    clusters = list(
        TopicCluster.objects.prefetch_related(
            Prefetch(
                "nodes",
                queryset=KnowledgeNode.objects.annotate(
                    lesson_count=Count("lessons", distinct=True),
                    assignment_count=Count("assignments", distinct=True),
                ).prefetch_related(
                    Prefetch(
                        "dependencies",
                        queryset=KnowledgeDependency.objects.select_related("prerequisite"),
                    )
                ),
            )
        )
    )
    for cluster in clusters:
        for node in cluster.nodes.all():
            node.ui_prerequisites = ", ".join(
                f"{dependency.prerequisite.code} ≥{dependency.min_mastery}%"
                for dependency in node.dependencies.all()
            ) or "—"

    lesson_totals = Lesson.objects.aggregate(
        total=Count("id"),
        with_video=Count("id", filter=~Q(video_url="")),
    )
    return {
        "node_count": KnowledgeNode.objects.exclude(
            node_type=KnowledgeNode.NodeType.GROUP
        ).count(),
        "lesson_count": lesson_totals["total"],
        "video_lesson_count": lesson_totals["with_video"],
        "assignment_count": Assignment.objects.count(),
        "content_gap_count": (
            len(assignments_without_solution)
            + len(lessons_without_content)
            + len(nodes_without_assignments)
        ),
        "assignments_without_solution": assignments_without_solution,
        "lessons_without_content": lessons_without_content,
        "nodes_without_assignments": nodes_without_assignments,
        "content_clusters": clusters,
    }


NODE_STATE_LABELS = {
    "locked": "закрыто",
    "available": "можно начинать",
    "in_progress": "в процессе",
    "mastered": "освоено",
    "decayed": "подзабылось",
}
POINT_TYPE_LABELS = {
    "lesson": "Урок",
    "practice": "Практика",
    "review": "Повтор",
    "mock": "Пробник",
    "variant": "Вариант части 1",
}
# Заголовки пунктов без темы: пробник и вариант относятся ко всему экзамену.
POINT_TITLES = {
    "mock": "Пробный экзамен",
    "variant": "Вариант первой части на время",
}
BACKLOG_STATUS_LABELS = {
    "open": "открыта",
    "in_review": "на интервальных повторах",
    "resolved": "закрыта",
    "merged": "объединена",
}
PLAN_STATUS_LABELS = {
    StudyPlanItem.Status.PENDING: "Запланировано",
    StudyPlanItem.Status.IN_PROGRESS: "В процессе",
    StudyPlanItem.Status.DONE: "Выполнено",
}


def xp_progress_percent(xp, level):
    level_start_xp = 100 * (level - 1) ** 2
    level_end_xp = 100 * level**2
    percent = round((xp - level_start_xp) * 100 / (level_end_xp - level_start_xp))
    return max(0, min(100, percent))


def journey_percent(start_score, predicted_score, target_score):
    if start_score is None:
        return 0
    score_range = target_score - start_score
    if not score_range:
        return 100 if predicted_score >= target_score else 0
    percent = round((predicted_score - start_score) * 100 / score_range)
    return max(0, min(100, percent))


def gauge_metrics(score):
    gauge_dash = 251.2
    clamped_score = max(0, min(100, score or 0))
    return {
        "dash": "251.2",
        "offset": f"{gauge_dash * (1 - clamped_score / 100):.2f}",
    }


def _plan_item_url(item) -> str:
    """Куда ведёт пункт плана: тема — в урок, повтор — сразу к задачам темы."""
    if item.node_id:
        url = reverse("lesson", args=[item.node_id])
        if item.item_type == StudyPlanItem.ItemType.REVIEW:
            url += "?context=review"
        return url
    return reverse("mocks")


def _prepare_plan_items(items):
    prepared = list(items)
    for item in prepared:
        item.ui_type_label = POINT_TYPE_LABELS[item.item_type]
        item.ui_status_label = PLAN_STATUS_LABELS[item.status]
        item.ui_title = item.node.title if item.node_id else POINT_TITLES.get(item.item_type, item.ui_type_label)
        item.ui_url = _plan_item_url(item)
        item.is_overdue = bool(
            item.due_date
            and item.status != StudyPlanItem.Status.DONE
            and item.due_date < timezone.localdate()
        )
    return prepared


def next_learning_action(student):
    """Resolve one actionable task without changing the planner's ordering."""
    running = MockExamResult.objects.filter(student=student, status="in_progress").order_by("started_at").first()
    if running:
        return {"url": reverse("mock_run", args=[running.pk]), "title": "Продолжить пробник"}
    reviews = daily_backlog(student)["today"]
    review = reviews[0] if reviews else None
    if review:
        return {"url": reverse("practice_backlog") + f"#review-{review.pk}", "title": "Повторить задачу"}
    plan = get_active_plan(student)
    item = plan.items.exclude(status=StudyPlanItem.Status.DONE).select_related("node").first() if plan else None
    if item and item.node_id:
        url = reverse("lesson", args=[item.node_id])
        title = f"Продолжить: {item.node.title}"
        if item.item_type == StudyPlanItem.ItemType.REVIEW:
            url += "?context=review"
            title = f"Повторить: {item.node.title}"
        return {"url": url, "title": title}
    if item and item.item_type == StudyPlanItem.ItemType.MOCK:
        return {"url": reverse("mocks"), "title": "Пройти пробник"}
    if item and item.item_type == StudyPlanItem.ItemType.VARIANT:
        from apps.mocks.services import next_uncompleted_variant

        variant = next_uncompleted_variant(student)
        url = reverse("mocks") + (f"#mock-{variant.pk}" if variant else "")
        return {"url": url, "title": "Пройти вариант части 1"}
    return {"url": reverse("diagnostics" if not plan else "practice_backlog"),
            "title": "Пройти диагностику" if not plan else "Повторить изученное"}


def dashboard_context(student, *, read_only=False):
    if not read_only:
        apply_decay(student)
    today = timezone.localdate()
    week_start = today - timedelta(days=today.weekday())
    plan = get_active_plan(student)
    trajectory = plan.trajectory if plan and plan.trajectory_id else None
    snapshot = ProgressSnapshot.objects.filter(student=student).first()
    forecast = ceiling_forecast(student) if plan else None
    gamification = gamification_snapshot(student)
    from apps.gamification.models import GamificationProfile

    gamification_profile = (
        GamificationProfile.objects.get(student=student)
        if read_only
        else GamificationProfile.objects.get_or_create(student=student)[0]
    )
    level = gamification["level"]
    level_start_xp = 100 * (level - 1) ** 2
    level_end_xp = 100 * level**2
    gamification = {
        **gamification,
        "level_start_xp": level_start_xp,
        "level_end_xp": level_end_xp,
        "xp_progress_percent": xp_progress_percent(gamification["xp"], level),
    }
    score_journey_percent = journey_percent(
        snapshot.start_score if snapshot else None,
        snapshot.predicted_score if snapshot else 0,
        student.target_score,
    )
    transitions = list(
        TrajectoryTransition.objects.filter(student=student, acknowledged=False)
        .select_related("from_trajectory", "to_trajectory")
    )
    from apps.progress.services import plan_contract, transition_explanation

    for transition in transitions:
        transition.explanations = transition_explanation(transition)
    return {
        "today_items": _prepare_plan_items(items_for_period(student, today, today)),
        "week_items": _prepare_plan_items(
            items_for_period(student, week_start, week_start + timedelta(days=6))
        ),
        "due_reviews": due_review_presentations(student),
        "backlog_state": backlog_state(student, today),
        "snapshot": snapshot,
        "target_score": student.target_score,
        "has_plan": plan is not None,
        "trajectory": trajectory,
        "major_changes": (
            plan.change_logs.filter(acknowledged=False).filter(
                Q(is_major=True) | Q(reason=PlanChangeLog.Reason.CARRY_OVER)
            ) if plan else []
        ),
        "trajectory_transitions": transitions,
        "forecast": forecast,
        "contract": plan_contract(student),
        "plan_phase": plan_phase(student),
        "gamification": gamification,
        "has_diagnostic": snapshot is not None and snapshot.start_score is not None,
        "journey_percent": score_journey_percent,
        "gauge": primary_gauge(student, forecast),
        "wallet_balance": _wallet_balance(student, read_only=read_only),
        "days_to_exam": (
            max((student.exam_date - today).days, 0) if student.exam_date else None
        ),
        "week_streak": _week_streak(student, today),
        "streak_badges": streak_badges(gamification_profile),
        "next_streak_badge": next_streak_badge(gamification_profile),
        "streak_unit": streak_unit(),
        "daily": _daily_banner(student),
        "next_action": next_learning_action(student),
        "offer_pvp": bool(plan and plan.items.filter(completed_at__date=today).exists()
                          and not plan.items.filter(due_date__lte=today).exclude(status="done").exists()),
    }


def _week_streak(student, today) -> list[bool]:
    """Были ли занятия в каждый день этой недели — семь ячеек для полосы серии."""
    week_start = today - timedelta(days=today.weekday())
    active_days = set(
        Attempt.objects.filter(
            student=student, created_at__date__gte=week_start, created_at__date__lte=today
        )
        .values_list("created_at__date", flat=True)
        .distinct()
    )
    return [(week_start + timedelta(days=offset)) in active_days for offset in range(7)]


def _daily_banner(student) -> dict | None:
    """Полоса задания дня для кабинета: награда и сколько осталось до полуночи."""
    from apps.content.services import challenge_state

    state = challenge_state(student)
    challenge = state.get("challenge")
    if challenge is None:
        return None
    now = timezone.localtime()
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    left = midnight - now
    hours, remainder = divmod(int(left.total_seconds()), 3600)
    return {
        "title": challenge.title or challenge.assignment.title,
        "solved": state.get("solved", False),
        "reward_xp": state.get("reward_xp", 0),
        "reward_coins": getattr(challenge, "reward_coins", 0),
        "time_left": f"{hours:02d}:{remainder // 60:02d}",
    }


def _wallet_balance(student, *, read_only=False) -> int:
    if read_only:
        from apps.economy.models import Wallet

        return Wallet.objects.get(student=student).balance
    from apps.economy.services import get_wallet

    return get_wallet(student).balance


def primary_gauge(student, forecast=None) -> dict:
    """Шкала первичных баллов: текущая оценка, интервал, цель и потолок.

    Ось одна и всегда первичная: перевод в тестовые нелинейный, поэтому
    смешивать единицы на одной линейке нельзя.
    """
    from apps.progress.services import (
        forecast_interval,
        max_primary_score,
        primary_for_scaled,
        primary_to_scaled,
    )

    interval = forecast_interval(student)
    maximum = max_primary_score() or 1
    low_primary = max(interval["primary"] - interval["sigma_primary"] * 1.28, 0)
    high_primary = min(interval["primary"] + interval["sigma_primary"] * 1.28, maximum)
    target_primary = primary_for_scaled(student.target_score)
    percent = lambda value: round(min(max(value / maximum, 0), 1) * 100, 2)  # noqa: E731

    gauge = {
        "max_primary": round(maximum, 1),
        "primary": interval["primary"],
        "scaled": interval["scaled"],
        "low_scaled": interval["low_scaled"],
        "high_scaled": interval["high_scaled"],
        "now_percent": percent(interval["primary"]),
        "band_left_percent": percent(low_primary),
        "band_width_percent": percent(high_primary) - percent(low_primary),
        "target_primary": target_primary,
        "target_scaled": student.target_score,
        "target_percent": percent(target_primary),
        "to_target_primary": round(max(target_primary - interval["primary"], 0), 1),
        # Сколько занятий это примерно значит: один пункт плана ≈ 0,5 первичного
        # балла по демо-данным — числу верить нельзя как прогнозу, но масштаб
        # ученику нужен.
        "to_target_lessons": max(
            1, round(max(target_primary - interval["primary"], 0) / 0.5)
        ) if target_primary > interval["primary"] else 0,
        "ticks": [round(maximum * step / 8, 1) for step in range(9)],
        "ceiling_primary": None,
        "ceiling_percent": None,
    }
    if forecast is not None and forecast.get("ceiling_score") is not None:
        ceiling_primary = primary_for_scaled(forecast["ceiling_score"])
        gauge["ceiling_primary"] = ceiling_primary
        gauge["ceiling_percent"] = percent(ceiling_primary)
        gauge["ceiling_scaled"] = forecast["ceiling_score"]
    gauge["scaled_check"] = primary_to_scaled(interval["primary"])
    return gauge


def knowledge_map_context(student, overlay=False, *, read_only=False):
    if not read_only:
        apply_decay(student)
    states = node_states(student)
    unreachable = set()
    if overlay:
        unreachable = set(ceiling_forecast(student)["unreachable_node_ids"])
    from apps.exams.models import ExamProfile, ExamTask

    profile = ExamProfile.objects.filter(is_active=True).only("id").first()
    exam_tasks = (
        list(ExamTask.objects.filter(profile=profile).order_by("number"))
        if profile is not None
        else []
    )
    active_task_numbers = {task.number for task in exam_tasks}
    nodes = list(
        KnowledgeNode.objects.exclude(node_type=KnowledgeNode.NodeType.GROUP)
        .select_related("cluster", "parent")
    )

    topics = []
    raw_masteries = {}
    for node in nodes:
        state = states[node.id]
        raw_masteries[node.id] = float(state["mastery"])
        task_numbers = sorted({int(number) for number in node.ege_task_numbers})
        if profile is not None:
            task_numbers = [number for number in task_numbers if number in active_task_numbers]
        topics.append({
            "id": node.id,
            "title": node.title,
            "tasks": task_numbers,
            "mastery": _map_percent(state["mastery"]),
            "state": state["state"],
            "state_label": NODE_STATE_LABELS[state["state"]],
            "decay_percent": _map_percent(state["decay_percent"]),
            "hours": float(node.hours_estimate),
            "group": node.parent.title if node.parent_id else "",
            "cluster": node.cluster.title,
            "reachable": node.id not in unreachable,
            "url": reverse("knowledge_node", args=[node.id]),
        })

    dependencies = list(
        KnowledgeDependency.objects.filter(
            node__node_type=KnowledgeNode.NodeType.ATOMIC,
            prerequisite__node_type=KnowledgeNode.NodeType.ATOMIC,
        ).values("prerequisite_id", "node_id", "kind", "min_mastery")
    )
    links = [
        {
            "from": dependency["prerequisite_id"],
            "to": dependency["node_id"],
            "kind": dependency["kind"],
            "min": dependency["min_mastery"],
            "met": (
                raw_masteries.get(dependency["prerequisite_id"], 0)
                >= dependency["min_mastery"]
            ),
        }
        for dependency in dependencies
    ]

    topics_by_task: dict[int, list[dict]] = {task.number: [] for task in exam_tasks}
    for topic in topics:
        for number in topic["tasks"]:
            if number in topics_by_task:
                topics_by_task[number].append(topic)
    tasks = []
    for task in exam_tasks:
        task_topics = topics_by_task[task.number]
        tasks.append({
            "number": task.number,
            "part": task.exam_part,
            "points": task.max_score,
            "title": task.title,
            "mastery": (
                _map_percent(
                    sum(raw_masteries[topic["id"]] for topic in task_topics)
                    / len(task_topics)
                )
                if task_topics else 0
            ),
            "topic_count": len(task_topics),
            "mastered_count": sum(topic["state"] == "mastered" for topic in task_topics),
            "unreachable_count": sum(not topic["reachable"] for topic in task_topics),
        })

    return {
        "ceiling_overlay": overlay,
        "map": {
            "threshold": settings.MASTERY_THRESHOLD,
            "tasks": tasks,
            "task_edges": build_task_edges(topics, links),
            "topics": topics,
            "links": links,
        },
    }


def _map_percent(value) -> int:
    return max(0, min(100, round(float(value))))


def build_task_edges(topics: list[dict], links: list[dict]) -> list[dict]:
    """Собрать рёбра заданий по правилам отображения карты.

    Связь тем ``P → N`` отображается между заданиями только для узкой темы P,
    относящейся не более чем к двум заданиям ЕГЭ. Связи ``related`` не
    учитываются; общие задания и пересекающиеся наборы заданий не образуют
    рёбер. При агрегации приоритет вида связи: ``prerequisite``, затем
    ``soft_prerequisite``, затем ``supports``. Из двух встречных рёбер
    остаётся более тяжёлое, а при равном весе удаляются оба. Это правила
    представления карты, а не изменение методических данных графа.
    """
    tasks_by_topic = {topic["id"]: topic["tasks"] for topic in topics}
    kind_strength = {
        "supports": 1,
        "soft_prerequisite": 2,
        "prerequisite": 3,
    }
    edges: dict[tuple[int, int], dict] = {}
    for link in links:
        link_kind = str(getattr(link["kind"], "value", link["kind"]))
        if link_kind == KnowledgeDependency.Kind.RELATED.value:
            continue
        source_tasks = tasks_by_topic.get(link["from"], [])
        if len(source_tasks) > 2:
            continue
        target_tasks = tasks_by_topic.get(link["to"], [])
        for source_task in source_tasks:
            for target_task in target_tasks:
                if (
                    source_task == target_task
                    or target_task in source_tasks
                    or source_task in target_tasks
                ):
                    continue
                key = (source_task, target_task)
                edge = edges.setdefault(
                    key,
                    {
                        "from": source_task,
                        "to": target_task,
                        "weight": 0,
                        "kind": "supports",
                    },
                )
                edge["weight"] += 1
                if kind_strength[link_kind] > kind_strength[edge["kind"]]:
                    edge["kind"] = link_kind

    resolved = dict(edges)
    for key in sorted(edges):
        reverse = (key[1], key[0])
        if reverse not in edges or key >= reverse:
            continue
        if edges[key]["weight"] > edges[reverse]["weight"]:
            resolved.pop(reverse)
        elif edges[key]["weight"] < edges[reverse]["weight"]:
            resolved.pop(key)
        else:
            resolved.pop(key)
            resolved.pop(reverse)
    return [resolved[key] for key in sorted(resolved)]


def knowledge_node_context(student, node_id):
    node = get_object_or_404(
        KnowledgeNode.objects.select_related("cluster").prefetch_related(
            _published_lessons_prefetch("lessons", "theory_blocks")
        ),
        pk=node_id,
    )
    state = node_states(student)[node.id]
    mistakes = []
    for item in MistakeBacklogItem.objects.filter(student=student, node=node).select_related(
        "assignment"
    ):
        mistakes.append(
            {
                "assignment": item.assignment.title,
                "status": BACKLOG_STATUS_LABELS[item.status],
                "error_type": ERROR_TYPE_LABELS[item.error_type],
                "error_count": item.error_count,
                "created_at": item.created_at,
            }
        )
    materials = published_learning_materials(node)
    return {
        "node": node,
        "node_state": {**state, "label": NODE_STATE_LABELS[state["state"]]},
        "theory_blocks": materials["theory_blocks"],
        "conspect_pages": materials["conspect_pages"],
        "mistakes": mistakes,
    }


MATCH_MODE_HINTS = {
    "speed": "Задачи из тренировки. Правило выбираете сами: кто быстрее решит "
             "восемь или кто больше решит за отведённое время.",
    "quiz": "Вопросы по теории с четырьмя вариантами. Кто первым нажал верный — "
            "тот и забрал очки.",
    "board": "Пять тем, цены от 100 до 500. Ход по очереди, промах списывает "
             "цену клетки. Тридцать секунд на ответ.",
}


def part1_task_numbers() -> list[int]:
    """Номера заданий части 1 по активному профилю экзамена."""
    from apps.exams.models import ExamProfile

    profile = ExamProfile.active()
    if profile is None:
        from apps.exams.blueprint import TASKS

        return [number for number, part, *_rest in TASKS if part == 1]
    return list(
        profile.tasks.filter(exam_part=1).order_by("number").values_list("number", flat=True)
    )


def arena_context(student) -> dict:
    """Арена: друзья, вызовы, идущие и сыгранные партии."""
    from apps.arena.ranks import rank_for_rating
    from apps.arena.models import ArenaProfile, Friendship, Match
    from apps.arena.matchmaking import profiles_by_student_id
    from apps.arena.services import friends_of, rank, rewarded_today, DAILY_REWARDED_MATCHES

    matches = list(
        Match.objects.filter(participants__student=student)
        .prefetch_related("participants__student__user")
        .distinct()
        .order_by("-created_at")[:12]
    )
    participants_by_match = {
        match.pk: list(match.participants.all()) for match in matches
    }
    profile_map = profiles_by_student_id(
        participant.student
        for participants in participants_by_match.values()
        for participant in participants
        if participant.student_id is not None
    )
    if student.pk not in profile_map:
        profile_map.update(profiles_by_student_id([student]))
    active, invites, history = [], [], []
    for match in matches:
        participants = participants_by_match[match.pk]
        me = next((row for row in participants if row.student_id == student.pk), None)
        other = next((row for row in participants if row.student_id != student.pk), None)
        results = rank(match) if match.is_finished else []
        for participant in results:
            if not participant.is_bot and participant.student_id is not None:
                profile = profile_map.get(participant.student_id)
                participant.rank_code = rank_for_rating(
                    profile.rating if profile else ArenaProfile.BASE_RATING
                )["code"]
        row = {
            "match": match,
            "opponent": other.title if other else "—",
            "mine_done": me.finished_at is not None if me else False,
            "results": results,
            # В «своей игре» ход по очереди: список партий должен говорить,
            # ждут вас или соперника, иначе игрок не понимает, куда идти.
            "my_turn": (
                match.mode == Match.Mode.BOARD
                and me is not None
                and match.turn_participant_id == me.pk
            ),
        }
        row["waiting"] = match.is_waiting
        if match.status == Match.Status.FINISHED:
            history.append(row)
        elif match.status == Match.Status.INVITED and match.created_by_id != student.pk:
            invites.append(row)
        elif match.status in (
            Match.Status.ACTIVE, Match.Status.INVITED, Match.Status.LOBBY
        ):
            # Партия в сборе игроков — тоже идущая: из списка она пропадать не
            # должна, иначе игрок не найдёт, куда вернуться.
            active.append(row)
    own_profile = profile_map.get(student.pk)
    arena_rating = own_profile.rating if own_profile else ArenaProfile.BASE_RATING
    return {
        "friends": list(friends_of(student)),
        "incoming": list(
            Friendship.objects.filter(
                to_student=student, status=Friendship.Status.PENDING
            ).select_related("from_student__user")
        ),
        "outgoing": list(
            Friendship.objects.filter(
                from_student=student, status=Friendship.Status.PENDING
            ).select_related("to_student__user")
        ),
        "active_matches": active,
        "match_invites": invites,
        "match_history": history,
        "mode_hints": MATCH_MODE_HINTS,
        "arena_rating": arena_rating,
        "arena_rank": rank_for_rating(arena_rating),
        # Номера части 1 берутся из профиля экзамена: их стало тринадцать,
        # и список в форме не должен жить своей жизнью.
        "part1_numbers": part1_task_numbers(),
        "rewarded_today": rewarded_today(student),
        "reward_limit": DAILY_REWARDED_MATCHES,
    }


def leagues_context(student) -> dict:
    """Экран лиги. Всё считает сервис лиг: страница только рисует."""
    from apps.gamification.leagues import league_state

    from apps.gamification.models import LEAGUE_ORDER, League

    state = league_state(student)
    current = LEAGUE_ORDER.index(state["league"])
    return {
        **state,
        # Лестница лиг: ученик должен видеть, куда он поднимается и сколько
        # ступеней впереди, иначе «Дельта» — просто слово.
        # Лиги выше текущей закрыты: показывать награду, до которой ученик
        # ещё не добрался, — значит обесценить путь к ней. Силуэт со знаком
        # вопроса честнее: ступень есть, но что там — пока не показываем.
        "ladder": [
            {
                "code": code,
                "label": League(code).label if index <= current else "",
                "is_current": index == current,
                "is_passed": index < current,
                "is_locked": index > current,
            }
            for index, code in enumerate(LEAGUE_ORDER)
        ],
        # Подпись зоны вылета/повышения нужна в двух местах — считаем один раз.
        "promotion_note": (
            f"Топ-{state['promotion_places']} переходят в следующую лигу"
        ),
    }


def arena_match_context(student, match_id) -> dict:
    """Экран партии. Состояние приходит из того же API, что и ходы.

    Открыть экран — и значит сесть за стол: партия начинается, когда это
    сделали оба. Отмечаем это здесь, а не только в скрипте, чтобы игрок не
    видел мигающего «ждём вас» на собственном экране.
    """
    from apps.arena.api import match_payload
    from apps.arena.models import Match
    from apps.arena.services import join_match

    match = get_object_or_404(Match, pk=match_id, participants__student=student)
    join_match(match, student)
    match.refresh_from_db()
    return {"match": match, "state": match_payload(match, student)}


def schedule_context(student, year=None, month=None):
    """Календарь: план, повторы и дедлайны на сетке месяца."""
    from apps.planning.schedule import month_schedule

    def as_int(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    schedule = month_schedule(student, as_int(year), as_int(month))
    plan = get_active_plan(student)
    return {
        "schedule": schedule,
        "month_label": MONTH_LABELS[schedule["month"] - 1],
        # Сколько тем не поместилось до экзамена при текущей нагрузке. Молчать
        # об этом нельзя: расписание выглядело бы полным планом, которым оно
        # не является.
        "unplanned_nodes": plan.unplanned_nodes if plan else 0,
        "weekly_hours": student.weekly_hours,
    }


MONTH_LABELS = [
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
]


def plan_due_dates(student) -> dict[tuple[int, str], dict]:
    """Даты и история переносов: (узел, тип пункта) → данные пункта."""
    from apps.planning.models import StudyPlanItem
    from apps.planning.services import get_active_plan

    plan = get_active_plan(student)
    if plan is None:
        return {}
    return {
        (item.node_id, item.item_type): {
            "due_date": item.due_date,
            "carried_from": item.carried_from,
        }
        for item in plan.items.all()
    }


def track_context(student):
    states = node_states(student)
    due_dates = plan_due_dates(student)
    open_mistake_nodes = set(
        MistakeBacklogItem.objects.filter(
            student=student,
            status__in=MistakeBacklogItem.active_statuses(),
        ).values_list("assignment__skill_tags__node_id", flat=True)
    )
    clusters = []
    current_assigned = False
    position = 0
    task_progress = node_task_progress(student)
    for cluster in TopicCluster.objects.prefetch_related(_published_lessons_prefetch()):
        points = []
        cluster_has_mistakes = False
        for node in cluster.nodes.all():
            # Папка не превращается в точку дорожки: заниматься по ней нечем.
            if node.is_group:
                continue
            state_data = states[node.id]
            for lesson in node.lessons.all():
                point = _track_point(
                    "lesson", lesson.title, state_data, position, node.id,
                    task_progress, **due_dates.get((node.id, "lesson"), {}),
                )
                # Текущей не может быть уже пройденная точка: иначе «продолжить»
                # ведёт туда, где всё решено.
                if not current_assigned and not point["is_done"] and state_data["state"] in {
                    "available", "in_progress", "decayed"
                }:
                    _make_current(point)
                    current_assigned = True
                points.append(point)
                position += 1
            point = _track_point(
                "practice", f"Практика: {node.title}", state_data, position, node.id,
                task_progress, **due_dates.get((node.id, "practice"), {}),
            )
            if not current_assigned and state_data["state"] in {
                "available", "in_progress", "decayed"
            }:
                _make_current(point)
                current_assigned = True
            points.append(point)
            position += 1
            cluster_has_mistakes = cluster_has_mistakes or node.id in open_mistake_nodes
        if cluster_has_mistakes:
            points.append(
                _track_point(
                    "review",
                    f"Отработка: {cluster.title}",
                    {"state": "available", "mastery": 0, "unmet_conditions": []},
                    position,
                )
            )
            position += 1
        done_points = sum(1 for point in points if point["is_done"])
        clusters.append({
            "title": cluster.title,
            "color": cluster.color,
            "points": points,
            "percent": round(done_points * 100 / len(points)) if points else 0,
        })
    mocks = []
    for mock in MockExam.objects.filter(is_active=True, is_showcase=False):
        mocks.append(
            _track_point(
                "mock",
                mock.title,
                {"state": "available", "mastery": 0, "unmet_conditions": []},
                position,
            )
        )
        position += 1
    all_points = [point for cluster in clusters for point in cluster["points"]]
    done = sum(1 for point in all_points if point["is_done"])
    # «До пробника» — сколько тем осталось закрыть в текущем разделе: у ученика
    # это единственный ориентир, зачем ему следующие точки.
    current_cluster = next(
        (cluster for cluster in clusters if any(p["is_current"] for p in cluster["points"])),
        None,
    )
    to_mock = (
        sum(1 for point in current_cluster["points"] if not point["is_done"])
        if current_cluster else 0
    )
    return {
        "track_clusters": clusters,
        "mock_points": mocks,
        "track_done": done,
        "track_total": len(all_points),
        "track_to_mock": f"{to_mock} тем" if to_mock else "готово",
    }


def homework_context(student) -> dict:
    """Выданные домашки с прогрессом и ссылкой на занятие по теме."""
    from apps.content.models import HomeworkSubmission
    from apps.content.services import homework_progress, is_overdue

    submissions = (
        HomeworkSubmission.objects.filter(student=student)
        .select_related("homework", "homework__lesson__node")
        .prefetch_related("homework__tasks__assignment__skill_tags__node")
    )
    rows = []
    for submission in submissions:
        tasks = []
        for task in submission.homework.tasks.all():
            tag = task.assignment.skill_tags.first()
            tasks.append({
                "assignment": task.assignment,
                "node": tag.node if tag else None,
                "url": reverse("lesson", args=[tag.node_id]) if tag else None,
            })
        progress = homework_progress(submission)
        rows.append({
            "submission": submission,
            "homework": submission.homework,
            "progress": progress,
            "percent": (
                round(progress["solved"] * 100 / progress["total"])
                if progress["total"] else 0
            ),
            "overdue": is_overdue(submission),
            "tasks": tasks,
        })
    return {
        "homework_rows": rows,
        "open_count": sum(
            1 for row in rows
            if row["submission"].status != HomeworkSubmission.Status.CHECKED
        ),
    }


WEEKDAY_LABELS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
WEEKDAY_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def daily_challenge_context(student, *, read_only=False) -> dict:
    """Задание дня: сама задача, награда, серия и неделя занятий."""
    from apps.content.services import challenge_state
    from apps.gamification.models import GamificationProfile

    state = challenge_state(student)
    challenge = state.get("challenge")
    node = None
    if challenge is not None:
        tag = challenge.assignment.skill_tags.select_related("node").first()
        node = tag.node if tag else None

    today = timezone.localdate()
    week = _week_streak(student, today)
    profile = (
        GamificationProfile.objects.get(student=student)
        if read_only
        else GamificationProfile.objects.get_or_create(student=student)[0]
    )
    banner = _daily_banner(student)
    return {
        "challenge": challenge,
        "solved": state.get("solved", False),
        "reward_xp": state.get("reward_xp", 0),
        "node": node,
        "attempt_context": Attempt.Context.LESSON,
        "today": today,
        "time_left": banner["time_left"] if banner else "—",
        "streak_current": profile.streak_current,
        "next_streak": profile.streak_current + 1,
        # Неделя серии: закрашенные дни — те, в которые ученик отвечал.
        "week_days": [
            {
                "done": done,
                "is_today": index == today.weekday(),
                "label": WEEKDAY_LABELS[index],
                "short": WEEKDAY_SHORT[index],
            }
            for index, done in enumerate(week)
        ],
        "week_done": sum(week),
    }


def shop_context(student, *, read_only=False) -> dict:
    """Витрина: баланс, косметика и расходники с их эффектами."""
    from apps.economy.models import InventoryItem, ShopItem
    from apps.economy.services import active_boost, get_wallet, storefront
    from apps.gamification.models import GamificationProfile

    inventory = list(
        InventoryItem.objects.filter(student=student).select_related("item")
    )
    owned = {entry.item_id for entry in inventory}
    equipped = {entry.item_id for entry in inventory if entry.is_equipped}
    wallet = (
        student.wallet
        if read_only
        else get_wallet(student)
    )
    items, boosts = [], []
    for item in storefront(student=student):
        row = {
            "item": item,
            "owned": item.id in owned,
            "equipped": item.id in equipped,
            "affordable": wallet.balance >= item.price_coins,
            "is_consumable": item.effect != ShopItem.Effect.NONE,
            "effect_note": _effect_note(item),
        }
        (boosts if row["is_consumable"] else items).append(row)

    profile = (
        GamificationProfile.objects.get(student=student)
        if read_only
        else GamificationProfile.objects.get_or_create(student=student)[0]
    )
    boost = active_boost(student)
    return {
        "balance": wallet.balance,
        "shop_items": items,
        "boost_items": boosts,
        "shop_cards": [_shop_card(row, wallet.balance) for row in boosts + items],
        "owned_count": len(owned),
        "recent_entries": list(wallet.entries.all()[:10]),
        "streak_freezes": profile.streak_freezes,
        "active_boost": boost,
        "has_equipped": bool(equipped),
    }


# Витрина макета показывает предмет карточкой: иконка в тонированном квадрате,
# ярлык, описание и цена. Иконку и тон выбираем по слоту и эффекту — товар
# должен читаться до того, как ученик прочитал название.
SHOP_ICONS = {
    "avatar": ("i-star", "indigo"),
    "frame": ("i-medal", "gold"),
    "theme": ("i-moon", "violet"),
    "badge": ("i-medal", "gold"),
    "boost": ("i-bolt", "indigo"),
}
SHOP_EFFECT_ICONS = {
    # Заморозка серии — потушенное пламя из макета: снежинка сама по себе не
    # говорит, что именно замораживают.
    "streak_freeze": ("i-flame-ice", "ice"),
    "xp_boost": ("i-bolt", "indigo"),
}
# Подписи слотов на ярлыке: в модели у выбора нет русских названий, а менять
# choices ради подписи — лишняя миграция.
SHOP_SLOT_LABELS = {"avatar": "аватар", "frame": "рамка", "theme": "тема", "badge": "значок"}
# Косметику показываем самой вещью, а не условной иконкой: аватар — аватаром,
# рамку — на аватаре ученика, тему — её цветами. Код без рисунка остаётся
# на иконке слота.
SHOP_ART_CODES = {
    "theme": {"dark", "sunrise", "forest", "graphite"},
    "badge": {"streak7"},
}


def _shop_card(row: dict, balance: int) -> dict:
    """Карточка витрины: что нарисовать и что написать на ярлыке."""
    from apps.economy.models import ShopItem

    item = row["item"]
    icon, tone = SHOP_EFFECT_ICONS.get(
        item.effect, SHOP_ICONS.get(item.slot, ("i-sigma", "indigo"))
    )
    if row["equipped"]:
        tag, tag_class = "надето", "success-soft"
    elif row["owned"]:
        tag = "получено" if item.tier == ShopItem.Tier.REWARD else "куплено"
        tag_class = "chip-mute"
    elif item.effect == ShopItem.Effect.STREAK_FREEZE:
        tag, tag_class = "защита серии", "chip-brand"
    elif item.effect == ShopItem.Effect.XP_BOOST:
        tag, tag_class = "ускоритель", "warning-soft"
    else:
        tag, tag_class = SHOP_SLOT_LABELS.get(item.slot, item.get_slot_display().lower()), "chip-mute"
    has_art = item.effect == ShopItem.Effect.NONE and item.code in SHOP_ART_CODES.get(item.slot, set())
    from apps.economy.catalog import TIER_LABELS, reward_note
    return {
        **row,
        "icon": icon,
        "tone": tone,
        "tag": tag,
        "tag_class": tag_class,
        # Аватар и рамку показываем ими самими, а не значком слота: витрина
        # косметики, на которой не видно вещь, — это прайс-лист, а не витрина.
        "art_kind": item.slot if item.slot in ("avatar", "frame") else "",
        "tier_label": (
            TIER_LABELS.get(item.tier, "")
            if item.tier in (ShopItem.Tier.ANIMATED, ShopItem.Tier.REWARD) else ""
        ),
        "frosted": item.effect == ShopItem.Effect.STREAK_FREEZE,
        "group": "boost" if row["is_consumable"] else item.slot,
        # Описания карточек — подписи, а не предложения: без точки в конце,
        # даже если в панели её поставили.
        "description": (item.description or row.get("effect_note") or (
            reward_note(item.slot, item.code)
            if item.tier == ShopItem.Tier.REWARD else "Оформление кабинета"
        )).rstrip("."),
        "available": row["owned"] or row["affordable"],
        "missing": max(item.price_coins - balance, 0),
        # Купленную косметику цена только путает: платить второй раз не за что.
        # У расходников цена остаётся — их покупают повторно.
        "show_price": row["is_consumable"] or not row["owned"],
        # Косметику можно примерить до покупки: слот и код нужны интерфейсу,
        # чтобы показать вещь на месте, ничего не сохраняя.
        "previewable": not row["is_consumable"] and not row["equipped"],
        "code": item.code,
        "art": item.slot if has_art else "",
    }


def _effect_note(item) -> str:
    """Человеческая подпись к расходнику: что именно он делает."""
    from apps.economy.models import ShopItem

    if item.effect == ShopItem.Effect.STREAK_FREEZE:
        days = max(item.effect_value, 1)
        return f"Спасает серию при пропуске: {days} дн."
    if item.effect == ShopItem.Effect.XP_BOOST:
        return f"+{item.effect_value} % опыта на {item.duration_hours} ч"
    return ""


def node_task_progress(student) -> dict[int, dict]:
    """Сколько задач темы решено верно — по всем узлам сразу.

    Ученик видит на дорожке не только состояние узла, но и движение внутри
    темы: без этого верный ответ не отражается нигде, пока не сменится статус.
    """
    totals = dict(
        KnowledgeNode.objects.annotate(
            total=Count("assignments", distinct=True)
        ).values_list("id", "total")
    )
    solved = dict(
        KnowledgeNode.objects.filter(
            assignments__attempts__student=student,
            assignments__attempts__is_correct=True,
        )
        .annotate(solved=Count("assignments", distinct=True))
        .values_list("id", "solved")
    )
    return {
        node_id: {
            "solved": solved.get(node_id, 0),
            "total": total,
            "percent": round(solved.get(node_id, 0) * 100 / total) if total else 0,
        }
        for node_id, total in totals.items()
    }


def _track_point(point_type, title, state_data, position, node_id=None,
                 task_progress=None, due_date=None, carried_from=None):
    state = state_data["state"]
    mastery_percent = max(0, min(100, round(float(state_data.get("mastery", 0)))))
    progress = (task_progress or {}).get(node_id, {"solved": 0, "total": 0, "percent": 0})
    unlock_conditions = [
        {
            **condition,
            "current_mastery": round(float(condition["current_mastery"])),
        }
        for condition in state_data.get("unmet_conditions", [])
    ]
    unlock_tooltip = "; ".join(
        f"Тема {condition['title']} — нужно {condition['required_mastery']}%, "
        f"сейчас {condition['current_mastery']}%"
        for condition in unlock_conditions
    )
    # Урок считается пройденным, когда решены все его задачи: ученик уже сделал
    # работу, и точка на дорожке не должна ждать порога освоения темы. Практика
    # закрывается порогом — это другой критерий и другая точка.
    tasks_done = progress["total"] > 0 and progress["solved"] >= progress["total"]
    is_done = state == "mastered" or (point_type == "lesson" and tasks_done)
    # Иконка точки берётся из спрайта: символы в тексте выглядели служебными.
    if point_type == "review":
        visual_state, marker, url = "review", "↻", reverse("practice_backlog")
        icon = "i-repeat"
    elif point_type == "mock":
        visual_state, marker, url = "mock", "🏆", reverse("mocks")
        icon = "i-cup"
    else:
        visual_state = "mastered" if is_done else state
        marker = "✓" if is_done else ("🔒" if state == "locked" else "●")
        url = reverse("lesson", args=[node_id]) if state != "locked" else None
        icon = "i-check" if is_done else ("i-lock" if state == "locked" else "i-bolt")
    return {
        "type": point_type,
        "type_label": POINT_TYPE_LABELS[point_type],
        "title": title,
        "state": state,
        "state_label": NODE_STATE_LABELS.get(state, state),
        "node_id": node_id,
        "is_done": is_done,
        "is_current": False,
        "visual_state": visual_state,
        "marker": marker,
        "icon": icon,
        "mastery_percent": mastery_percent,
        "progress_style": f"--track-progress: {mastery_percent}%",
        # Прогресс по задачам темы: «решено 3 из 5» видно сразу после ответа.
        "tasks_solved": progress["solved"],
        "tasks_total": progress["total"],
        "tasks_percent": progress["percent"],
        "position": position % 5,
        "position_class": f"track-pos-{position % 5}",
        "unlock_conditions": unlock_conditions,
        "unlock_tooltip": unlock_tooltip,
        "url": url,
        "is_clickable": url is not None,
        # Дата из плана: дорожка отвечает «что дальше», расписание — «когда»,
        # и одно без другого заставляет ученика держать план в голове.
        "due_date": due_date,
        "carried_from": carried_from,
        "is_overdue": bool(
            due_date and not is_done and due_date < timezone.localdate()
        ),
    }


def _make_current(point):
    point.update({"is_current": True, "visual_state": "current", "marker": "★"})


def lesson_context(student, node_id, attempt_context=Attempt.Context.LESSON):
    node = get_object_or_404(KnowledgeNode, pk=node_id)
    materials = published_learning_materials(node)
    # Черновики методиста ученику не показываем; ссылка на плеер собирается
    # моделью, потому что для Kinescope достаточно идентификатора ролика.
    video_lessons = list(
        published_lessons(node).exclude(video_url="")
    )
    queue = practice_queue(student, node)
    tasks = [
        {"assignment": assignment, "phase": "warmup", "phase_label": "Старое слабое место"}
        for assignment in queue["warmup"]
    ] + [
        {"assignment": assignment, "phase": "new", "phase_label": "Новая тема"}
        for assignment in queue["new"]
    ]
    sessions = {
        session.assignment_id: session
        for session in AiHintSession.objects.filter(
            student=student,
            assignment_id__in=[task["assignment"].id for task in tasks],
        ).prefetch_related(
            Prefetch(
                "messages",
                queryset=AiHintMessage.objects.filter(is_blocked=False),
            )
        )
    }
    for task in tasks:
        task["hint_session"] = sessions.get(task["assignment"].id)

    from apps.content.lessons import lesson_stages, review_stats, task_stats
    from apps.gamification.services import gamification_snapshot
    from apps.economy.services import get_wallet

    stages = lesson_stages(student, node)
    review = review_stats(student, node)
    snapshot = gamification_snapshot(student)
    mastery = node_states(student)[node.id]
    current_stage = next(stage["key"] for stage in stages if stage["is_current"])
    if attempt_context == Attempt.Context.REVIEW:
        # A scheduled retention review is topic practice, not a return to theory.
        current_stage = "tasks"
    return {
        "node": node,
        "video_lessons": video_lessons,
        "theory_blocks": materials["theory_blocks"],
        "conspect_pages": materials["conspect_pages"],
        "tasks": tasks,
        "attempt_context": attempt_context,
        "mentor_enabled": mentor_available(attempt_context),
        "stages": stages,
        "current_stage": current_stage,
        "lesson_is_complete": all(stage["is_done"] for stage in stages),
        "task_stats": task_stats(student, node),
        "due_node_reviews": review["due"],
        "open_mistakes": review["open_count"],
        "mastery_percent": round(float(mastery["mastery"]), 1),
        "mastery_threshold": settings.MASTERY_THRESHOLD,
        "start_xp": snapshot["xp"],
        "start_level": snapshot["level"],
        "start_coins": get_wallet(student).balance,
    }


def diagnostics_context(student) -> dict:
    """Входная диагностика: что пройти и что она уже показала."""
    from apps.diagnostics.entry_set import ENTRY_DIAGNOSTIC_TITLE
    from apps.diagnostics.models import DiagnosticResult
    from apps.diagnostics.services import entry_diagnostic

    results = list(
        DiagnosticResult.objects.filter(
            student=student,
            test__title=ENTRY_DIAGNOSTIC_TITLE,
        )
        .select_related("test")
        .order_by("-started_at")[:5]
    )
    last_completed = next(
        (result for result in results if result.status == DiagnosticResult.Status.COMPLETED),
        None,
    )
    in_progress = next(
        (result for result in results if result.status == DiagnosticResult.Status.IN_PROGRESS),
        None,
    )
    test = entry_diagnostic()
    return {
        "tests": [{"test": test, "count": test.assignments.count()}] if test else [],
        "results": results,
        "last_completed": last_completed,
        "in_progress": in_progress,
        "has_plan": get_active_plan(student) is not None,
    }


def diagnostic_run_context(student, result_id) -> dict:
    """Прохождение диагностики: задачи одной страницей, без таймера."""
    from apps.diagnostics.models import DiagnosticResult
    from apps.diagnostics.services import diagnostic_assignments

    result = get_object_or_404(
        DiagnosticResult.objects.select_related("test"), pk=result_id, student=student
    )
    return {
        "result": result,
        "assignments": diagnostic_assignments(result.test),
        "is_open": result.status == DiagnosticResult.Status.IN_PROGRESS,
    }


def practice_backlog_context(student):
    items = MistakeBacklogItem.objects.filter(student=student).select_related(
        "assignment", "node"
    )
    prepared = [
        {
            "assignment": item.assignment.title,
            "node": item.node.title,
            "status": BACKLOG_STATUS_LABELS[item.status],
            "error_type": ERROR_TYPE_LABELS[item.error_type],
            "error_count": item.error_count,
            "resolved_at": item.resolved_at,
            "is_resolved": item.status in MistakeBacklogItem.closed_statuses(),
        }
        for item in items
    ]
    queue = daily_backlog(student)
    return {
        "backlog_items": [item for item in prepared if not item["is_resolved"]],
        "resolved_items": [item for item in prepared if item["is_resolved"]],
        "due_reviews": due_review_presentations(student, reviews=queue["today"]),
        "waiting_count": queue["waiting_count"],
        "waiting_days_estimate": queue["waiting_days_estimate"],
        "expert_reviews": expert_verdicts(student),
    }


EXPERT_STATUS_LABELS = {
    ExpertReviewRequest.Status.SUBMITTED: "на проверке",
    ExpertReviewRequest.Status.REVIEWED: "проверено",
    ExpertReviewRequest.Status.NEEDS_RESUBMISSION: "вернули на доработку",
}


def expert_verdicts(student, limit: int = 8) -> list[dict]:
    """Что сказал эксперт по работам второй части.

    Без этого списка вердикт виден только в полке ошибок, а работа, которую
    вернули на доработку, не видна ученику нигде — и он не знает, что от него
    ждут повторной загрузки.
    """
    from apps.expert_review.evidence import missing_required_steps

    requests = (
        ExpertReviewRequest.objects.filter(student=student).exclude(
            status=ExpertReviewRequest.Status.DRAFT
        )
        .select_related("assignment")
        .prefetch_related("step_marks__step__node")
        .order_by("-created_at")[:limit]
    )
    return [
        {
            "id": review.id,
            # «Минус балл» ничему не учит. Шаги, которые не сошлись, — учат:
            # ученик видит, что именно доделать.
            "missing_steps": [
                {
                    "order": step.order,
                    "description": step.description,
                    "stage": step.get_stage_display(),
                    "node": step.node.title,
                }
                for step in missing_required_steps(review)
            ],
            "assignment": review.assignment,
            "assignment_id": review.assignment_id,
            "status": review.status,
            "status_label": EXPERT_STATUS_LABELS.get(review.status, review.status),
            "needs_resubmission": (
                review.status == ExpertReviewRequest.Status.NEEDS_RESUBMISSION
            ),
            "is_pending": review.status == ExpertReviewRequest.Status.SUBMITTED,
            "score": review.total_score,
            "max_score": review.assignment.max_score,
            "lost_points": review.lost_points,
            "comment": review.comment,
            "reviewed_at": review.reviewed_at,
            "created_at": review.created_at,
        }
        for review in requests
    ]


LEVER_MIN_HOURS, LEVER_MAX_HOURS = 1, 24


def _lever_percent(hours) -> float:
    """Позиция отметки на ползунке нагрузки, в процентах."""
    if not hours:
        return 0.0
    hours = min(max(int(hours), LEVER_MIN_HOURS), LEVER_MAX_HOURS)
    span = LEVER_MAX_HOURS - LEVER_MIN_HOURS
    return round((hours - LEVER_MIN_HOURS) / span * 100, 1)


def forecast_context(student):
    from apps.exams.models import ExamTask
    from apps.progress.services import (
        active_exam_profile,
        forecast_interval,
        plan_contract,
        profile_coverage,
    )

    plan = get_active_plan(student)
    forecast = ceiling_forecast(student)
    coverage = profile_coverage()
    profile = active_exam_profile()
    unmapped = set(coverage.get("unmapped_numbers", []))
    numbers = []
    if profile is not None:
        numbers = [
            {"number": number, "mapped": number not in unmapped}
            for number in ExamTask.objects.filter(profile=profile)
            .order_by("number")
            .values_list("number", flat=True)
        ]
    return {
        "forecast": forecast,
        "contract": plan_contract(student),
        "plan_phase": plan_phase(student),
        "target_score": student.target_score,
        "trajectory": plan.trajectory if plan and plan.trajectory_id else None,
        "gauge": primary_gauge(student, forecast),
        "interval": forecast_interval(student),
        "coverage": {**coverage, "numbers": numbers},
        # Год, структура и происхождение шкалы. Прогноз в тестовых баллах
        # честен ровно настолько, насколько официальна таблица перевода:
        # пока Рособрнадзор её не опубликовал, об этом надо говорить прямо.
        "exam_profile": profile,
        "scale_is_official": profile.scale_is_official if profile else True,
        # Где на ползунке стоит рекомендованная нагрузка: ползунок идёт от 1
        # до 24 часов, отметка ставится в тех же координатах.
        "recommended_percent": _lever_percent(forecast.get("recommended_hours")),
    }


MOCK_STATUS_LABELS = {
    MockExamResult.Status.IN_PROGRESS: "в процессе",
    MockExamResult.Status.PART1_CHECKED: "на проверке ч.2",
    MockExamResult.Status.COMPLETED: "завершён",
}


def mocks_context(student):
    exams = list(
        MockExam.objects.filter(is_active=True, is_showcase=False).prefetch_related(
            "assignments"
        )
    )
    latest = {}
    for result in (
        MockExamResult.objects.filter(student=student)
        .select_related("exam")
        .order_by("exam_id", "-started_at")
    ):
        latest.setdefault(result.exam_id, result)
    active = []
    for exam in exams:
        result = latest.get(exam.id)
        active.append({"exam": exam, "latest_result": result})
    history = [
        {"result": result, "status_label": MOCK_STATUS_LABELS[result.status]}
        for result in MockExamResult.objects.filter(student=student)
        .select_related("exam")
        .order_by("-started_at")
    ]
    return {"active_mocks": active, "mock_history": history}


def mock_run_context(student, result_id):
    result = get_object_or_404(
        MockExamResult.objects.select_related("exam").prefetch_related("exam__assignments"),
        pk=result_id,
        student=student,
    )
    return {
        "result": result,
        "part1_assignments": result.exam.assignments.filter(exam_part=1),
        "part2_assignments": result.exam.assignments.filter(exam_part=2),
        "draft_state": {"answers": result.draft_answers, "revision": result.draft_revision,
                        "uploaded": list(result.expert_reviews.values_list("assignment_id", flat=True))},
    }


def mock_result_context(student, result_id):
    result = get_object_or_404(
        MockExamResult.objects.select_related("exam").prefetch_related(
            "expert_reviews__assignment"
        ),
        pk=result_id,
        student=student,
    )
    reviews = list(result.expert_reviews.all())
    for review in reviews:
        review.sla_deadline = review.created_at + timedelta(hours=review.sla_hours)
    return {
        "result": result,
        "status_label": MOCK_STATUS_LABELS[result.status],
        "reviews": reviews,
    }


def parent_context(parent, *, read_only=False):
    from apps.progress.services import (
        build_parent_report,
        localize_parent_report_payload,
        plan_contract,
    )

    child = parent.children.select_related("user").first()
    if child is None:
        return {"child": None}
    report = build_parent_report(child, persist=not read_only)
    payload = localize_parent_report_payload(report.payload)
    raw_distribution = payload.get("error_type_distribution", {})
    max_error_count = max(raw_distribution.values(), default=0)
    distribution = [
        {
            "label": ERROR_TYPE_LABELS.get(error_type, error_type),
            "count": count,
            "percent": round(count * 100 / max_error_count) if max_error_count else 0,
        }
        for error_type, count in raw_distribution.items()
    ]
    risks = [
        {
            "text": risk,
            "severity": (
                "danger"
                if "просроч" in risk.lower() or "пробник" in risk.lower()
                else "warning"
            ),
        }
        for risk in payload.get("risks", [])
    ]
    score = payload.get("dynamics", {}).get("current_predicted_score") or 0
    delta = payload.get("dynamics", {}).get("delta")
    if delta is None:
        delta_label, delta_class = "без изменений", "muted"
    elif delta > 0:
        delta_label, delta_class = f"+{delta}", "success"
    elif delta < 0:
        delta_label, delta_class = f"−{abs(delta)}", "danger"
    else:
        delta_label, delta_class = "без изменений", "muted"
    gauge = gauge_metrics(score)
    return {
        "child": child,
        "contract": plan_contract(child),
        "report": report,
        "report_data": payload,
        "error_distribution": distribution,
        "risk_cards": risks,
        "gauge_dash": gauge["dash"],
        "gauge_offset": gauge["offset"],
        "week_end": report.week_start + timedelta(days=6),
        "delta_label": delta_label,
        "delta_class": delta_class,
    }
