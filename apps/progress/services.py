"""Forecast (текущий балл + потолок с рычагами), snapshots, weekly reports."""
from copy import deepcopy
from dataclasses import replace
from datetime import date
from datetime import timedelta
from math import ceil

from django.conf import settings
from django.core.cache import cache
from django.db.models import Sum
from django.utils import timezone

from apps.grammar import ru_plural
from apps.engine.ceiling import simulate_ceiling
from apps.engine.dto import EdgeDTO, EngineParams, NodeState, TaskWeight
from apps.engine.forecast import expected_primary as engine_expected_primary
from apps.engine.forecast import probability_correct, scaled_score
from apps.exams.models import ExamProfile
from apps.exams.services import (
    active_exam_profile as exam_active_profile,
    max_primary_score as exam_max_primary_score,
    profile_task_weights,
    task_weights_for_nodes,
)
from apps.knowledge.models import SkillMastery
from apps.knowledge.services import gates, learnable_nodes
from apps.planning.models import StudyPlanItem
from apps.planning.services import get_active_plan
from apps.practice.models import Attempt, MistakeBacklogItem

from .charts import forecast_chart
from .models import ForecastObservation, ParentReport, ProgressSnapshot

WEAK_TOPIC_LIMIT = 5

TRAJECTORY_REASON_LABELS = {
    "target_score": "изменена цель",
    "poor_mock": "результат пробника",
    "frequent_mistakes": "частые ошибки",
    "inactivity": "перерыв в занятиях",
    "decay": "тема подзабылась",
    "manual": "ручная корректировка",
}


def transition_explanation(transition) -> list[str]:
    """Return complete, human-readable reasons without exposing internal codes."""
    evidence = transition.evidence or {}
    reasons = transition.reasons or []
    sentences = []
    for reason in reasons:
        if reason == "frequent_mistakes" and evidence:
            trigger_topic = evidence.get("trigger_topic")
            trigger_count = evidence.get("trigger_count")
            threshold = evidence.get("threshold")
            if trigger_topic and trigger_count is not None and threshold is not None:
                mistake_phrase = ru_plural(
                    trigger_count,
                    "неисправленная ошибка",
                    "неисправленные ошибки",
                    "неисправленных ошибок",
                )
                accumulated = ru_plural(trigger_count, "накопилась", "накопились", "накопилось")
                sentences.append(
                    f"По теме «{trigger_topic}» {accumulated} {trigger_count} {mistake_phrase} — "
                    f"при {threshold} и больше мы снижаем темп, чтобы сначала закрыть пробел."
                )
            topics = evidence.get("topics") or []
            if topics:
                rendered = ", ".join(f"{item['title']} — {item['count']}" for item in topics)
                days = evidence.get("breakdown_days", evidence.get("period_days", 7))
                day_word = ru_plural(days, "день", "дня", "дней")
                sentences.append(
                    f"За последние {days} {day_word} больше всего ошибок в темах: {rendered}."
                )
            error_types = [
                item for item in (evidence.get("error_types") or [])
                if item.get("label") not in {"unknown", "тип уточняется"}
                and item.get("error_type") != "unknown"
            ]
            if error_types:
                rendered = ", ".join(
                    f"{item['label']} — {item['count']}" for item in error_types
                )
                sentences.append(f"Чаще всего: {rendered}.")
            examples = evidence.get("examples") or []
            if examples:
                task_word = ru_plural(len(examples), "задача", "задачи", "задачи")
                sentences.append(
                    f"Например, {task_word} "
                    + ", ".join(f"«{title}»" for title in examples)
                    + "."
                )
        elif reason == "poor_mock" and evidence:
            title = evidence.get("mock_title") or "Пробник"
            primary = evidence.get("primary_score")
            scaled = evidence.get("scaled_score")
            required_primary = evidence.get("required_primary_score")
            required_scaled = evidence.get("required_scaled_score")
            scores = []
            if primary is not None:
                scores.append(f"{primary} первичных при необходимых {required_primary}")
            if scaled is not None:
                scores.append(f"{scaled} тестовых при необходимых {required_scaled}")
            sentences.append(f"Пробник «{title}»: " + ", ".join(scores) + ".")
        elif reason == "inactivity" and evidence:
            days = evidence.get("idle_days", 0)
            sentences.append(
                f"Перерыв в занятиях — {days} {ru_plural(days, 'день', 'дня', 'дней')}."
            )
        else:
            sentences.append(TRAJECTORY_REASON_LABELS.get(reason, "изменение траектории"))
    return sentences
PLAN_ITEM_TYPE_LABELS = {
    "lesson": "Урок",
    "practice": "Практика",
    "review": "Повтор",
    "mock": "Пробник",
    "Lesson": "Урок",
    "Practice": "Практика",
    "Review": "Повтор",
    "Mock": "Пробник",
}


def localize_parent_report_payload(payload: dict) -> dict:
    """Локализовать и новые, и ранее сохранённые payload отчёта."""
    localized = deepcopy(payload)
    trajectory = localized.get("trajectory") or {}
    trajectory["change_reasons"] = [
        (
            TRAJECTORY_REASON_LABELS[reason]
            if reason in TRAJECTORY_REASON_LABELS
            else reason
            if reason in TRAJECTORY_REASON_LABELS.values() or " " in reason
            else "другая причина"
        )
        for reason in trajectory.get("change_reasons", [])
    ]
    exam_date = trajectory.get("exam_date")
    if exam_date:
        try:
            trajectory["exam_date"] = date.fromisoformat(str(exam_date)).strftime("%d.%m.%Y")
        except ValueError:
            pass
    localized["trajectory"] = trajectory

    next_step = localized.get("next_step")
    if isinstance(next_step, str) and ":" in next_step:
        item_type, title = next_step.split(":", 1)
        localized["next_step"] = f"{PLAN_ITEM_TYPE_LABELS.get(item_type, item_type)}:{title}"
    return localized


def active_exam_profile() -> ExamProfile | None:
    return exam_active_profile()


def max_primary_score(profile: ExamProfile | None = None) -> float:
    """Максимум первичных баллов: из профиля, иначе из настроек."""
    return exam_max_primary_score(profile)


def _engine_params(profile: ExamProfile | None = None) -> EngineParams:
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
        # Профиль экзамена уже описывает весь экзамен: его баллы в сумме дают
        # максимум, нормировать не на что.
        normalize_by_task_weights=profile is None,
    )


def _profile_task_weights(profile: ExamProfile) -> list[TaskWeight]:
    """Задания экзамена как веса для движка.

    Задание без связанных узлов пропускается: методист ещё не разметил его,
    и приписывать ему вероятность по нулевому mastery — значит выдумывать
    баллы. В разборе такое задание видно с нулевым вкладом.
    """
    return profile_task_weights(profile)


def _forecast_dtos(
    student, mastery_override: dict[int, float] | None = None
) -> tuple[list[NodeState], list[TaskWeight], ExamProfile | None]:
    # Папки в прогноз не идут: своего освоения у них нет, а как узлы с нулём
    # они занижали бы балл ровно на число папок.
    nodes = list(learnable_nodes().select_related("cluster"))
    masteries = mastery_override if mastery_override is not None else dict(
        SkillMastery.objects.filter(student=student).values_list("node_id", "mastery")
    )
    practiced_at = dict(
        SkillMastery.objects.filter(student=student).values_list(
            "node_id", "last_practiced_at"
        )
    )
    states = [
        NodeState(
            node_id=node.id,
            mastery=float(masteries.get(node.id, 0.0)),
            last_practiced_at=practiced_at.get(node.id),
            weight=float(node.weight),
            cluster_weight=float(node.cluster.exam_weight),
            hours=float(node.effective_hours),
            is_embedded=node.is_embedded,
        )
        for node in nodes
    ]

    # Профиль экзамена — приоритетный источник: прогноз описывает экзамен, а
    # не содержимое банка задач.
    weight_set = task_weights_for_nodes(nodes)
    return states, weight_set.weights, weight_set.profile


def primary_to_scaled(primary: float) -> int:
    """Перевод первичных баллов в тестовые по таблице активного профиля.

    Пока профиля нет, используется таблица из настроек — так работает свежая
    установка.
    """
    profile = active_exam_profile()
    if profile is not None:
        return profile.scaled_for(primary)
    return scaled_score(primary, settings.PRIMARY_TO_SCALED)


def primary_for_scaled(scaled: int) -> float:
    """Сколько первичных нужно, чтобы получить такой тестовый балл.

    Обратная сторона таблицы перевода: цель ученик ставит в тестовых баллах, а
    вся шкала в интерфейсе живёт в первичных.
    """
    maximum = max_primary_score()
    step = 0.5
    primary = 0.0
    while primary <= maximum:
        if primary_to_scaled(primary) >= scaled:
            return round(primary, 1)
        primary += step
    return round(maximum, 1)


def expected_primary(student, mastery_override: dict[int, float] | None = None) -> float:
    """Ожидаемый первичный балл: Σ P(верно | mastery, IRT) · балл задания.

    Задания берутся из профиля экзамена, если он заполнен, иначе — из банка
    задач с нормировкой (прежнее поведение).
    """
    states, weights, profile = _forecast_dtos(student, mastery_override)
    return engine_expected_primary(states, weights, _engine_params(profile))


def profile_coverage(profile: ExamProfile | None = None) -> dict:
    """Насколько профиль размечен узлами графа.

    Незамапленные задания дают ноль и занижают прогноз — методист должен
    видеть это как задачу, а не гадать, почему прогноз низкий.
    """
    profile = profile if profile is not None else active_exam_profile()
    if profile is None:
        return {"profile": None, "tasks": 0, "mapped": 0, "unmapped_numbers": []}
    tasks = list(profile.tasks.prefetch_related("skills").all())
    unmapped = [task.number for task in tasks if not task.skills.all()]
    return {
        "profile": str(profile),
        "tasks": len(tasks),
        "mapped": len(tasks) - len(unmapped),
        "unmapped_numbers": unmapped,
        "unmapped_score": sum(
            task.max_score for task in tasks if not task.skills.all()
        ),
    }


def forecast_breakdown(student, mastery_override: dict[int, float] | None = None) -> list[dict]:
    """Разбор прогноза по заданиям экзамена: «задача 13 даёт +0.8 балла».

    Пусто, пока методисты не описали профиль экзамена. Задание без узлов
    показывается с нулевым вкладом — так видно, что профиль недоразмечен.
    """
    profile = active_exam_profile()
    if profile is None:
        return []
    states, _, _ = _forecast_dtos(student, mastery_override)
    params = _engine_params(profile)
    mastery_by_id = {state.node_id: state.mastery for state in states}

    breakdown = []
    for task in profile.tasks.prefetch_related("skills").all():
        skills = list(task.skills.all())
        weights = [max(float(skill.weight), 0.0) for skill in skills]
        total_weight = sum(weights)
        mastery = (
            sum(
                mastery_by_id.get(skill.node_id, 0.0) * weight
                for skill, weight in zip(skills, weights)
            )
            / total_weight
            if total_weight
            else 0.0
        )
        probability = (
            probability_correct(mastery, float(task.difficulty), params)
            if skills
            else 0.0
        )
        breakdown.append({
            "number": task.number,
            "exam_part": task.exam_part,
            "max_score": task.max_score,
            "difficulty": task.difficulty,
            "probability": round(probability, 3),
            "expected_points": round(probability * task.max_score, 2),
            "node_ids": [skill.node_id for skill in skills],
        })
    return breakdown


def calibrated_primary(student, mastery_override: dict[int, float] | None = None) -> float:
    """Ожидаемый первичный балл с поправкой по прошлым пробникам."""
    primary = expected_primary(student, mastery_override) + student.primary_calibration
    return min(max(primary, 0.0), max_primary_score())


def predict_score(student, mastery_override: dict[int, float] | None = None) -> tuple[int, float]:
    """(прогнозный тестовый балл с калибровкой, доля ожидаемых первичных).

    Поправка применяется до таблицы перевода: таблица нелинейна, и один и тот
    же сдвиг в тестовых баллах означал бы разную ошибку на разных участках
    шкалы.
    """
    primary = calibrated_primary(student, mastery_override)
    avg = primary / (max_primary_score() or 1) * 100
    return int(min(max(primary_to_scaled(primary), 0), 100)), round(avg, 2)


def forecast_sigma(student) -> float:
    """Стандартное отклонение ошибки прогноза в первичных баллах."""
    if student.calibration_samples == 0:
        return float(settings.FORECAST_PRIOR_SIGMA_PRIMARY)
    return max(student.primary_error_variance, 0.0) ** 0.5


def forecast_interval(student, mastery_override: dict[int, float] | None = None) -> dict:
    """Прогноз интервалом: одно число выглядит точнее, чем прогноз есть."""
    primary = calibrated_primary(student, mastery_override)
    half_width = settings.FORECAST_INTERVAL_Z * forecast_sigma(student)
    low = max(primary - half_width, 0.0)
    high = min(primary + half_width, max_primary_score())
    return {
        "primary": round(primary, 2),
        "scaled": int(min(max(primary_to_scaled(primary), 0), 100)),
        "low_scaled": int(min(max(primary_to_scaled(low), 0), 100)),
        "high_scaled": int(min(max(primary_to_scaled(high), 0), 100)),
        "sigma_primary": round(forecast_sigma(student), 2),
        "samples": student.calibration_samples,
        "calibration_primary": round(student.primary_calibration, 2),
    }


def calibrate_forecast(student, actual_primary: float, mock_result=None) -> ForecastObservation:
    """Сверить прогноз с фактом пробника и подтянуть модель.

    Всё считается в первичных баллах: и поправка, и разброс. Разброс копится
    как EMA квадрата остаточной ошибки — по нему строится интервал.
    """
    alpha = settings.FORECAST_CALIBRATION_ALPHA
    snapshot = mock_result.forecast_at_start if mock_result is not None else {}
    raw_predicted = snapshot["raw_primary"] if "raw_primary" in snapshot else expected_primary(student)
    error = float(actual_primary) - raw_predicted

    student.primary_calibration = round(
        (1 - alpha) * student.primary_calibration + alpha * error, 3
    )
    residual = error - student.primary_calibration
    variance = (
        residual ** 2
        if student.calibration_samples == 0
        else (1 - alpha) * student.primary_error_variance + alpha * residual ** 2
    )
    student.primary_error_variance = round(variance, 3)
    student.calibration_samples += 1
    student.save(
        update_fields=[
            "primary_calibration", "primary_error_variance", "calibration_samples"
        ]
    )
    return ForecastObservation.objects.create(
        student=student, mock_result=mock_result,
        predicted_primary=round(raw_predicted, 2), actual_primary=float(actual_primary),
        error=round(error, 2), calibration_after=student.primary_calibration,
    )


def calibration_report(student, limit: int = 20) -> dict:
    """Пары «прогноз — факт» и средняя ошибка: по ним видно, калиброван ли прогноз."""
    observations = list(student.forecast_observations.all()[:limit])
    errors = [observation.error for observation in observations]
    return {
        "samples": len(observations),
        "mean_error": round(sum(errors) / len(errors), 2) if errors else 0.0,
        "mean_absolute_error": (
            round(sum(abs(error) for error in errors) / len(errors), 2) if errors else 0.0
        ),
        "sigma_primary": round(forecast_sigma(student), 2),
        "observations": [
            {
                "predicted_primary": observation.predicted_primary,
                "actual_primary": observation.actual_primary,
                "error": observation.error,
                "created_at": observation.created_at,
            }
            for observation in observations
        ],
    }


def _prepare_ceiling(student, exam_date) -> dict:
    """Load invariant ceiling inputs once for one student/date scenario."""
    mastery_rows = list(SkillMastery.objects.filter(student=student).select_related("node"))
    review_masteries = [
        mastery
        for mastery in mastery_rows
        if mastery.peak_mastery >= settings.MASTERY_THRESHOLD
        or mastery.status == SkillMastery.Status.DECAYED
    ]
    ceiling_masteries = {mastery.node_id: mastery.mastery for mastery in mastery_rows}
    for mastery in review_masteries:
        ceiling_masteries[mastery.node_id] = mastery.peak_mastery
    states, weights, profile = _forecast_dtos(student, ceiling_masteries)
    params = _engine_params(profile)
    current_masteries = {mastery.node_id: mastery.mastery for mastery in mastery_rows}
    current_states = [
        replace(state, mastery=float(current_masteries.get(state.node_id, 0.0)))
        for state in states
    ]
    edges = [
        EdgeDTO(
            from_node_id=dependency.prerequisite_id,
            to_node_id=dependency.node_id,
            min_mastery=float(dependency.min_mastery),
        )
        # Потолок — это «что успею освоить», а поддерживающие связи ничего не
        # закрывают: считать их воротами значит занижать достижимое.
        for dependency in gates()
    ]
    days_left = (
        None
        if exam_date is None
        else max((exam_date - timezone.localdate()).days, 0)
    )
    from apps.planning.services import (
        planned_checkpoint_specs,
        preparation_start,
        review_cost_hours,
    )
    today = timezone.localdate()
    from apps.planning.phases import phase_for_date

    plan_start = preparation_start(student, today)
    phase = phase_for_date(
        plan_start,
        exam_date,
        today,
        consolidation_weeks=settings.PLAN_CONSOLIDATION_WEEKS,
        exam_phase_weeks=settings.PLAN_EXAM_PHASE_WEEKS,
    )
    review_hours = 0.0
    for mastery in review_masteries:
        cost = review_cost_hours(mastery.node)
        natural_due = max(
            today,
            timezone.localdate(mastery.peak_at)
            + timedelta(days=mastery.retention_days),
        )
        if exam_date is None or natural_due < exam_date:
            review_hours += cost
        if (
            exam_date is not None
            and phase.consolidation_starts_on is not None
            and not phase.consolidation_starts_on <= natural_due < exam_date
        ):
            review_hours += cost
    checkpoint_hours = sum(
        cost
        for _item_type, _due_date, cost in planned_checkpoint_specs(
            student, plan_start, today, exam_date
        )
    )
    from apps.practice.services import (
        backlog_weekly_load,
        pending_backlog_hours,
        repetition_share,
    )

    pending_hours = pending_backlog_hours(student, before=exam_date)
    weeks_left = ceil(days_left / 7) if days_left is not None and days_left > 0 else 0
    expected_backlog_hours = (
        backlog_weekly_load(student, on_date=today)["weekly_hours"] * weeks_left
    )
    repetition_shares = [
        repetition_share(student, today + timedelta(days=offset))
        for offset in range(days_left or 0)
    ]
    repetition_hours = review_hours + pending_hours + expected_backlog_hours
    repetition_capacity = sum(
        float(student.weekly_hours) / 7.0 * share
        for share in repetition_shares
    )
    current_primary = engine_expected_primary(current_states, weights, params)
    current_primary = min(
        max(current_primary + student.primary_calibration, 0.0),
        params.max_primary_score,
    )
    current_score = (
        profile.scaled_for(current_primary)
        if profile is not None
        else scaled_score(current_primary, settings.PRIMARY_TO_SCALED)
    )
    return {
        "states": states,
        "weights": weights,
        "profile": profile,
        "params": params,
        "edges": edges,
        "days_left": days_left,
        "reserved_hours": checkpoint_hours + min(
            repetition_hours, repetition_capacity
        ),
        "checkpoint_hours": checkpoint_hours,
        "repetition_hours": repetition_hours,
        "repetition_shares": repetition_shares,
        "current_score": int(min(max(current_score, 0), 100)),
        "calibration": student.primary_calibration,
    }


def _simulate_prepared_ceiling(prepared: dict, weekly_hours: int) -> dict:
    repetition_capacity = sum(
        float(weekly_hours) / 7.0 * share
        for share in prepared.get("repetition_shares", [])
    )
    reserved_hours = prepared.get("checkpoint_hours", 0.0) + min(
        prepared.get("repetition_hours", 0.0),
        repetition_capacity,
    )
    result = simulate_ceiling(
        prepared["states"],
        prepared["edges"],
        prepared["days_left"],
        weekly_hours,
        prepared["params"],
        reserved_hours=reserved_hours,
    )
    projected_states = [
        replace(state, mastery=result.mastery_profile.get(state.node_id, state.mastery))
        for state in prepared["states"]
    ]
    primary = engine_expected_primary(
        projected_states,
        prepared["weights"],
        prepared["params"],
    )
    primary = min(
        max(primary + prepared["calibration"], 0.0),
        prepared["params"].max_primary_score,
    )
    profile = prepared["profile"]
    ceiling_score = (
        profile.scaled_for(primary)
        if profile is not None
        else scaled_score(primary, settings.PRIMARY_TO_SCALED)
    )
    unreachable = list(result.unreachable_node_ids)
    return {
        "ceiling_score": max(
            int(min(max(ceiling_score, 0), 100)), prepared["current_score"]
        ),
        "reachable_node_ids": list(result.reachable_node_ids),
        "unreachable_node_ids": unreachable,
    }


def _contract_ceiling_runner(student):
    prepared = _prepare_ceiling(student, student.exam_date)
    return lambda hours: _simulate_prepared_ceiling(prepared, hours)


def ceiling_forecast(student, weekly_hours: int | None = None, exam_date=None) -> dict:
    """Потолок: чего реально достичь к экзамену при заданном темпе.

    Рычаги «поиграть ползунком» = вызов с другими weekly_hours / exam_date.
    Возвращает потолочный балл и списки достижимых/недостижимых узлов —
    последние подсвечиваются на карте оверлеем «что реально успеешь».
    """
    weekly_hours = weekly_hours or student.weekly_hours
    exam_date = exam_date or student.exam_date
    prepared = _prepare_ceiling(student, exam_date)
    simulated = _simulate_prepared_ceiling(prepared, weekly_hours)
    from apps.planning.services import recommended_weekly_hours

    recommended_hours = recommended_weekly_hours(student, exam_date)

    unreachable = simulated["unreachable_node_ids"]
    return {
        "current_score": prepared["current_score"],
        "ceiling_score": simulated["ceiling_score"],
        "weekly_hours": weekly_hours,
        "exam_date": exam_date,
        "reachable_node_ids": simulated["reachable_node_ids"],
        "unreachable_node_ids": unreachable,
        # Чем именно ограничен потолок. Без этого ползунок выглядит сломанным:
        # ученик двигает нагрузку, число стоит, и непонятно, что времени уже
        # хватает на весь материал, а упирается всё в объём программы.
        "limited_by": "scope" if not unreachable else "time",
        "unreachable_count": len(unreachable),
        "days_left": prepared["days_left"],
        # Сколько часов в неделю нужно, чтобы успеть всё к этой дате. Ученик
        # двигает ползунок наугад, пока ему не сказали, куда его двигать.
        "recommended_hours": recommended_hours,
    }


def _plan_contract_cache_key(student) -> str:
    profile = exam_active_profile()
    exam_date = student.exam_date.isoformat() if student.exam_date else "none"
    return (
        f"plan-contract:v2:{student.pk}:{timezone.localdate().isoformat()}:"
        f"{student.weekly_hours}:{student.target_score}:{exam_date}:"
        f"{profile.pk if profile else 'none'}"
    )


def plan_contract(student) -> dict:
    """Explain what the current pace can reach and what the target requires."""
    base = {
        "target_score": student.target_score,
        "weekly_hours": student.weekly_hours,
        "exam_date": student.exam_date,
        "forecast_score": None,
        "needed_hours": None,
        "best_score": None,
        "status": "no_data",
        "reason": None,
        "not_taken": [],
        "is_at_risk": False,
    }
    if student.exam_date is None:
        return {**base, "reason": "Не указана дата экзамена."}
    if not student.target_score:
        return {**base, "reason": "Не указана цель."}

    key = _plan_contract_cache_key(student)
    from apps.practice.models import ReviewSchedule

    has_pending_backlog = ReviewSchedule.objects.filter(
        backlog_item__student=student,
        backlog_item__status__in=MistakeBacklogItem.active_statuses(),
        status=ReviewSchedule.Status.PENDING,
    ).exists()
    cached = None if has_pending_backlog else cache.get(key)
    if cached is not None:
        return cached

    forecasts: dict[int, dict] = {}
    simulate = _contract_ceiling_runner(student)

    def forecast_at(hours: int) -> dict:
        if hours not in forecasts:
            forecasts[hours] = simulate(hours)
        return forecasts[hours]

    current = forecast_at(student.weekly_hours)
    maximum = int(settings.PLAN_CONTRACT_MAX_HOURS)
    best = forecast_at(maximum)
    target = student.target_score
    needed_hours = None
    if best["ceiling_score"] >= target:
        low, high = 1, maximum
        while low < high:
            middle = (low + high) // 2
            if forecast_at(middle)["ceiling_score"] >= target:
                high = middle
            else:
                low = middle + 1
        needed_hours = low

    forecast_score = current["ceiling_score"]
    if forecast_score >= target:
        status = "on_track"
    elif needed_hours is not None and needed_hours > student.weekly_hours:
        status = "needs_hours"
    else:
        status = "unreachable"

    from apps.knowledge.models import KnowledgeNode
    from apps.planning.services import exam_values_for_nodes

    unreachable_ids = current.get("unreachable_node_ids", [])
    unreachable = list(
        KnowledgeNode.objects.filter(pk__in=unreachable_ids).select_related("cluster")
    )
    values = exam_values_for_nodes(unreachable)
    unreachable.sort(key=lambda node: (-values.get(node.pk, 0.0), node.pk))
    result = {
        **base,
        "forecast_score": forecast_score,
        "needed_hours": needed_hours,
        "best_score": best["ceiling_score"],
        "status": status,
        "not_taken": [node.title for node in unreachable[:5]],
        "is_at_risk": status in {"needs_hours", "unreachable"},
    }
    if not has_pending_backlog:
        cache.set(key, result, timeout=60 * 60 * 24)
    return result


def students_at_risk(curator_user) -> list[dict]:
    """Active students visible to this curator, ordered by score shortfall."""
    from apps.accounts.models import StudentProfile
    from apps.web.permissions import is_methodist

    students = StudentProfile.objects.filter(
        user__is_active=True, is_showcase=False
    ).select_related("user")
    if not (curator_user.is_superuser or is_methodist(curator_user)):
        students = students.filter(
            groups__is_active=True,
            groups__curator=curator_user,
        ).distinct()
    rows = []
    for student in students:
        contract = plan_contract(student)
        if not contract["is_at_risk"]:
            continue
        rows.append(
            {
                "student": student,
                "contract": contract,
                "gap": max(
                    (contract["target_score"] or 0)
                    - (contract["forecast_score"] or 0),
                    0,
                ),
            }
        )
    return sorted(rows, key=lambda row: (-row["gap"], row["student"].pk))


def weak_topics(student, limit=WEAK_TOPIC_LIMIT) -> list[dict]:
    masteries = dict(
        SkillMastery.objects.filter(student=student).values_list("node_id", "mastery")
    )
    nodes = learnable_nodes().select_related("cluster")
    ranked = sorted(nodes, key=lambda n: masteries.get(n.id, 0))[:limit]
    return [
        {
            "node_id": n.id,
            "code": n.code,
            "title": n.title,
            "cluster": n.cluster.title,
            "mastery": masteries.get(n.id, 0),
        }
        for n in ranked
    ]


def create_snapshot(student) -> ProgressSnapshot:
    """Recalculated after each mock exam / diagnostic."""
    predicted, avg = predict_score(student)
    return ProgressSnapshot.objects.create(
        student=student,
        start_score=student.start_score,
        predicted_score=predicted,
        target_score=student.target_score,
        average_mastery=avg,
        weak_topics=weak_topics(student),
    )


def _progress_block(student, week_start, week_end) -> dict:
    """Прогресс по программе: сколько тем закрыто и что сдвинулось за неделю.

    Прогноз отвечает на «на какой балл идём», а этот блок — на «сколько
    программы пройдено»: без него родителю видно только колебания прогноза.
    """
    from apps.knowledge.services import node_states

    states = node_states(student)
    total = len(states)
    mastered = sum(1 for state in states.values() if state["state"] == "mastered")
    in_progress = sum(1 for state in states.values() if state["state"] == "in_progress")
    decayed = sum(1 for state in states.values() if state["state"] == "decayed")
    average = (
        round(sum(float(state["mastery"]) for state in states.values()) / total, 1)
        if total else 0.0
    )
    plan = get_active_plan(student)
    done_items = (
        plan.items.filter(status=StudyPlanItem.Status.DONE).count() if plan else 0
    )
    total_items = plan.items.count() if plan else 0
    solved_week = Attempt.objects.filter(
        student=student, is_correct=True,
        created_at__date__gte=week_start, created_at__date__lt=week_end,
    ).count()
    return {
        "nodes_total": total,
        "nodes_mastered": mastered,
        "nodes_in_progress": in_progress,
        "nodes_decayed": decayed,
        "average_mastery": average,
        "program_percent": round(mastered * 100 / total) if total else 0,
        "plan_items_done": done_items,
        "plan_items_total": total_items,
        "plan_percent": round(done_items * 100 / total_items) if total_items else 0,
        "solved_this_week": solved_week,
    }


def _trajectory_block(student, plan) -> dict:
    """Текущая траектория: какой сценарий выбран и держит ли его ученик."""
    from apps.planning.models import TrajectoryTransition

    trajectory = plan.trajectory if plan and plan.trajectory_id else None
    transition = (
        TrajectoryTransition.objects.filter(student=student)
        .select_related("from_trajectory", "to_trajectory")
        .order_by("-created_at")
        .first()
    )
    weekly_hours = student.weekly_hours
    planned_hours = trajectory.weekly_load_hours if trajectory else weekly_hours
    return {
        "title": trajectory.title if trajectory else "",
        "slug": trajectory.slug if trajectory else "",
        "target_min": trajectory.target_min if trajectory else None,
        "target_max": trajectory.target_max if trajectory else None,
        "weekly_load_hours": planned_hours,
        "student_weekly_hours": weekly_hours,
        # «Держит темп» — ученик заявил не меньше часов, чем требует сценарий.
        "keeps_pace": weekly_hours >= planned_hours,
        "exam_date": student.exam_date.strftime("%d.%m.%Y") if student.exam_date else None,
        "changed_at": transition.created_at.isoformat() if transition else None,
        "changed_from": (
            transition.from_trajectory.title
            if transition and transition.from_trajectory_id else ""
        ),
        "changed_to": transition.to_trajectory.title if transition else "",
        "change_reasons": transition_explanation(transition) if transition else [],
        "recovery_actions": list(transition.recovery_actions) if transition else [],
    }


def build_parent_report(student, week_start=None, *, persist=True) -> ParentReport:
    """Weekly pulse: факт недели, динамика, риски, слабые темы, следующий шаг."""
    today = timezone.localdate()
    week_start = week_start or today - timedelta(days=today.weekday())
    week_end = week_start + timedelta(days=7)

    attempts = Attempt.objects.filter(
        student=student, created_at__date__gte=week_start, created_at__date__lt=week_end
    )
    solved = attempts.filter(is_correct=True).count()
    total = attempts.count()

    from apps.ai_mentor.models import AiHintMessage

    hints_used = AiHintMessage.objects.filter(
        session__student=student,
        role=AiHintMessage.Role.MENTOR,
        is_blocked=False,
        created_at__date__gte=week_start, created_at__date__lt=week_end,
    ).count()

    from apps.mocks.models import MockExamResult

    mocks_completed = MockExamResult.objects.filter(
        student=student,
        completed_at__date__gte=week_start,
        completed_at__date__lt=week_end,
    ).count()

    # Замер прогноза делает ночная джоба, но родителю нельзя показывать прочерк
    # только потому, что Celery не запущен: если сегодняшнего замера нет, он
    # снимается здесь. Один замер в день — история не засоряется.
    if not ProgressSnapshot.objects.filter(
        student=student, created_at__date=today
    ).exists():
        create_snapshot(student)
    snapshots = list(
        ProgressSnapshot.objects.filter(student=student).order_by("-created_at")[:8]
    )
    scores = [snapshot.predicted_score for snapshot in reversed(snapshots)]
    current = scores[-1] if scores else None
    previous = scores[-2] if len(scores) > 1 else None
    delta = (scores[-1] - scores[0]) if len(scores) > 1 else None
    # График динамики: геометрия считается на сервере, чтобы картинка была
    # одинаковой в браузере, в тестах и в будущей выгрузке отчёта.
    chart = forecast_chart(list(reversed(snapshots)), target_score=student.target_score)

    open_mistakes = (
        MistakeBacklogItem.objects.filter(
            student=student, status__in=MistakeBacklogItem.active_statuses()
        )
        .count()
    )
    from apps.practice.services import backlog_state

    current_backlog_state = backlog_state(student, today)
    error_type_distribution = {
        row["error_type"]: row["total"]
        for row in (
            MistakeBacklogItem.objects.filter(
                student=student, status__in=MistakeBacklogItem.active_statuses()
            )
            .values("error_type")
            .annotate(total=Sum("error_count"))
        )
    }
    plan = get_active_plan(student)
    overdue = (
        plan.items.filter(
            status=StudyPlanItem.Status.PENDING, due_date__lt=today
        ).count()
        if plan
        else 0
    )

    risks = []
    if total == 0:
        risks.append("На этой неделе не было активности.")
    if overdue:
        risks.append(f"Просрочено пунктов плана: {overdue}.")
    if current_backlog_state["status"] == "piling":
        waiting = current_backlog_state["waiting"]
        days_to_clear = current_backlog_state["days_to_clear"]
        risks.append(
            f"Отработка копится: {waiting} "
            f"{ru_plural(waiting, 'задача ждёт', 'задачи ждут', 'задач ждут')}, "
            f"при нынешнем темпе — около {days_to_clear} "
            f"{ru_plural(days_to_clear, 'день', 'дня', 'дней')}."
        )

    next_item = (
        plan.items.filter(status=StudyPlanItem.Status.PENDING)
        .select_related("node")
        .first()
        if plan
        else None
    )
    next_step = (
        f"{PLAN_ITEM_TYPE_LABELS.get(next_item.item_type, next_item.item_type)}: {next_item.node.title}"
        if next_item and next_item.node
        else "Пройти входную диагностику."
    )

    payload = {
        "week_fact": {
            "attempts": total,
            "solved": solved,
            "hints_used": hints_used,
            "mocks_completed": mocks_completed,
            # Занятия недели считаются по факту закрытия, а не по сроку в
            # плане: пункт с прошлой недели, сделанный сегодня, — работа этой
            # недели, а несделанный пункт с этой недели работой не является.
            "plan_items_done": (
                plan.items.filter(
                    status=StudyPlanItem.Status.DONE,
                    item_type__in=[
                        StudyPlanItem.ItemType.LESSON,
                        StudyPlanItem.ItemType.PRACTICE,
                    ],
                    completed_at__date__gte=week_start,
                    completed_at__date__lt=week_end,
                ).count()
                if plan
                else 0
            ),
        },
        "dynamics": {
            "current_predicted_score": current,
            "previous_predicted_score": previous,
            "delta": delta,
            "chart": chart,
            "measurements": len(scores),
            "start_score": student.start_score,
            "target_score": student.target_score,
        },
        "progress": _progress_block(student, week_start, week_end),
        "trajectory": _trajectory_block(student, plan),
        "risks": risks,
        "weak_topics": weak_topics(student),
        "error_type_distribution": error_type_distribution,
        "next_step": next_step,
    }
    payload = localize_parent_report_payload(payload)
    if not persist:
        existing = ParentReport.objects.filter(
            student=student, week_start=week_start
        ).first()
        return existing or ParentReport(
            student=student, week_start=week_start, payload=payload
        )
    report, _ = ParentReport.objects.update_or_create(
        student=student, week_start=week_start, defaults={"payload": payload}
    )
    return report
