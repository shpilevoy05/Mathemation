"""Deterministic graph ordering and greedy study selection."""
from collections import deque
from collections.abc import Sequence

from .dto import EdgeDTO, EngineParams, NodeState, TaskWeight
from .forecast import expected_primary, probability_correct


def topological_order(
    node_states: Sequence[NodeState], edges: Sequence[EdgeDTO]
) -> list[NodeState]:
    """Put prerequisites first and prefer higher score weight among ties."""
    by_id = {node.node_id: node for node in node_states}
    ids = set(by_id)
    incoming = {node_id: set() for node_id in ids}
    outgoing = {node_id: set() for node_id in ids}
    for edge in edges:
        if edge.from_node_id in ids and edge.to_node_id in ids:
            if by_id[edge.from_node_id].mastery >= edge.min_mastery:
                continue
            incoming[edge.to_node_id].add(edge.from_node_id)
            outgoing[edge.from_node_id].add(edge.to_node_id)

    score_weight = lambda node_id: -(
        by_id[node_id].weight * by_id[node_id].cluster_weight
    )
    ready = sorted(
        (node_id for node_id, prerequisites in incoming.items() if not prerequisites),
        key=score_weight,
    )
    queue = deque(ready)
    result: list[NodeState] = []
    emitted: set[int] = set()
    while queue:
        node_id = queue.popleft()
        if node_id in emitted:
            continue
        result.append(by_id[node_id])
        emitted.add(node_id)
        for dependant_id in sorted(outgoing[node_id], key=score_weight):
            incoming[dependant_id].discard(node_id)
            if not incoming[dependant_id]:
                queue.append(dependant_id)

    # Knowledge graphs should be acyclic; retain source order defensively.
    result.extend(node for node in node_states if node.node_id not in emitted)
    return result


def greedy_pending_nodes(
    node_states: Sequence[NodeState],
    edges: Sequence[EdgeDTO],
    params: EngineParams,
) -> list[NodeState]:
    """Backward-compatible planner entry point using node score weights."""
    tasks = [
        TaskWeight(
            assignment_id=node.node_id,
            node_ids=(node.node_id,),
            max_score=max(node.weight * node.cluster_weight, 0.0),
            difficulty=3.0,
        )
        for node in node_states
    ]
    return greedy_plan(node_states, edges, tasks, params)


def study_cost_hours(node: NodeState, params: EngineParams) -> float:
    if node.is_embedded:
        return 0.0
    base_hours = node.study_hours(params.hours_per_node)
    if base_hours <= 0:
        base_hours = 1.0
    attainable = params.attainable_mastery or 1.0
    missing_share = (params.attainable_mastery - node.mastery) / attainable
    return base_hours * max(params.plan_min_cost_share, missing_share)


def greedy_plan(
    node_states: Sequence[NodeState],
    edges: Sequence[EdgeDTO],
    task_weights: Sequence[TaskWeight],
    params: EngineParams,
) -> list[NodeState]:
    """Greedily maximize expected primary-score gain per study hour."""
    by_id = {node.node_id: node for node in node_states}
    required_prerequisites = {
        edge.from_node_id
        for edge in edges
        if edge.from_node_id in by_id
        and by_id[edge.from_node_id].mastery < edge.min_mastery
    }
    pending_ids = {
        node.node_id
        for node in node_states
        if node.mastery < params.mastery_threshold
        or node.node_id in required_prerequisites
    }
    source_order = {node.node_id: index for index, node in enumerate(node_states)}
    projected = {node.node_id: node.mastery for node in node_states}
    prerequisites = {node_id: [] for node_id in pending_ids}
    for edge in edges:
        if edge.to_node_id in prerequisites:
            prerequisites[edge.to_node_id].append(edge)

    result: list[NodeState] = []
    remaining = set(pending_ids)
    tasks_by_node: dict[int, list[tuple[int, float]]] = {
        node_id: [] for node_id in by_id
    }
    task_masteries: list[float] = []
    task_weight_sums: list[float] = []
    for task_index, task in enumerate(task_weights):
        if task.node_weights and len(task.node_weights) == len(task.node_ids):
            node_weights = [max(float(weight), 0.0) for weight in task.node_weights]
        else:
            node_weights = [1.0] * len(task.node_ids)
        weight_sum = sum(node_weights)
        weighted_mastery = sum(
            projected.get(node_id, 0.0) * weight
            for node_id, weight in zip(task.node_ids, node_weights)
        )
        task_weight_sums.append(weight_sum)
        task_masteries.append(weighted_mastery / weight_sum if weight_sum else 0.0)
        coefficients: dict[int, float] = {}
        for node_id, weight in zip(task.node_ids, node_weights):
            if node_id in tasks_by_node:
                coefficients[node_id] = coefficients.get(node_id, 0.0) + weight
        for node_id, coefficient in coefficients.items():
            tasks_by_node[node_id].append((task_index, coefficient))
    task_probabilities = [
        probability_correct(
            mastery,
            task.difficulty,
            params,
            task.discrimination,
        )
        for mastery, task in zip(task_masteries, task_weights)
    ]
    task_total_weight = sum(max(task.max_score, 0.0) for task in task_weights)
    node_total_weight = sum(
        max(state.weight * state.cluster_weight, 0.0) for state in node_states
    )
    baseline = expected_primary(node_states, task_weights, params)
    attainable_probability = probability_correct(
        params.attainable_mastery, 3.0, params
    )
    node_probabilities = {
        node_id: probability_correct(mastery, 3.0, params)
        for node_id, mastery in projected.items()
    }
    study_costs = {
        node_id: study_cost_hours(node, params) for node_id, node in by_id.items()
    }
    raw_gain_cache: dict[int, float] = {}

    def candidate_raw_gain(node_id: int) -> float:
        cached = raw_gain_cache.get(node_id)
        if cached is not None:
            return cached
        if projected[node_id] >= params.attainable_mastery:
            return 0.0
        if task_weights:
            if not task_total_weight:
                return 0.0
            raw_gain = 0.0
            mastery_delta = params.attainable_mastery - projected[node_id]
            for task_index, coefficient in tasks_by_node[node_id]:
                task = task_weights[task_index]
                before_mastery = task_masteries[task_index]
                weight_sum = task_weight_sums[task_index]
                after_mastery = (
                    before_mastery + mastery_delta * coefficient / weight_sum
                    if weight_sum
                    else 0.0
                )
                after = probability_correct(
                    after_mastery,
                    task.difficulty,
                    params,
                    task.discrimination,
                )
                raw_gain += (
                    after - task_probabilities[task_index]
                ) * max(task.max_score, 0.0)
            if params.normalize_by_task_weights:
                raw_gain = raw_gain / task_total_weight * params.max_primary_score
        else:
            node = by_id[node_id]
            weight = max(node.weight * node.cluster_weight, 0.0)
            raw_gain = (
                attainable_probability - node_probabilities[node_id]
            ) * weight
            if not node_total_weight:
                return 0.0
            if params.normalize_by_task_weights:
                raw_gain = raw_gain / node_total_weight * params.max_primary_score
        raw_gain_cache[node_id] = raw_gain
        return raw_gain

    def candidate_gain(node_id: int) -> float:
        raw_gain = candidate_raw_gain(node_id)
        return min(max(baseline + raw_gain, 0.0), params.max_primary_score) - baseline

    while remaining:
        available = [
            node_id
            for node_id in remaining
            if all(
                projected.get(edge.from_node_id, 0.0) >= edge.min_mastery
                for edge in prerequisites[node_id]
            )
        ]
        if not available:
            break

        def priority(node_id: int) -> tuple[float, float, int]:
            gain = candidate_gain(node_id)
            node = by_id[node_id]
            if study_costs[node_id] == 0:
                return (float("-inf"), -(node.weight * node.cluster_weight), source_order[node_id])
            return (
                -(gain / study_costs[node_id]),
                -(node.weight * node.cluster_weight),
                source_order[node_id],
            )

        selected_id = min(available, key=priority)
        selected_gain = candidate_gain(selected_id)
        result.append(by_id[selected_id])
        remaining.remove(selected_id)
        previous_mastery = projected[selected_id]
        projected[selected_id] = max(previous_mastery, params.attainable_mastery)
        mastery_delta = projected[selected_id] - previous_mastery
        if mastery_delta:
            for task_index, coefficient in tasks_by_node[selected_id]:
                weight_sum = task_weight_sums[task_index]
                if weight_sum:
                    task_masteries[task_index] += mastery_delta * coefficient / weight_sum
                    task = task_weights[task_index]
                    task_probabilities[task_index] = probability_correct(
                        task_masteries[task_index],
                        task.difficulty,
                        params,
                        task.discrimination,
                    )
                    for affected_id in task.node_ids:
                        raw_gain_cache.pop(affected_id, None)
        baseline += selected_gain

    # Cycles, missing prerequisites and unattainable thresholds remain defensive.
    result.extend(
        node
        for node in node_states
        if node.node_id in remaining
    )
    return result
