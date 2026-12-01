"""Database-free tests for the pure learning engine."""
from dataclasses import replace
from datetime import datetime, timezone
import random

from django.test import SimpleTestCase

from apps.engine.ceiling import simulate_ceiling
from apps.engine.decay import decayed_mastery, next_intervals
from apps.engine.dto import EdgeDTO, EngineParams, NodeState, TaskWeight
from apps.engine.forecast import expected_primary, probability_correct, scaled_score
from apps.engine.mastery import bkt_update
from apps.engine.planner import greedy_plan, study_cost_hours, topological_order


PARAMS = EngineParams(
    mastery_threshold=70,
    decay_grace_days=14,
    decay_rate_per_day=0.02,
    max_primary_score=32,
    hours_per_node=2,
    attainable_mastery=85,
    plan_min_cost_share=0.25,
    bkt_alpha=0.3,
    forecast_calibration_alpha=0.3,
    theta_scale=6,
    b_step=1.2,
    default_discrimination=1,
    guess=0,
    review_intervals_days=(1, 3, 7, 30),
    review_ease=1.6,
    min_review_interval_days=1,
    max_review_interval_days=60,
)


def node(node_id: int, mastery: float = 0, weight: float = 1) -> NodeState:
    return NodeState(
        node_id=node_id,
        mastery=mastery,
        last_practiced_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        weight=weight,
        cluster_weight=1,
    )


def reference_greedy_plan(
    node_states: list[NodeState],
    edges: list[EdgeDTO],
    task_weights: list[TaskWeight],
    params: EngineParams,
) -> list[NodeState]:
    """Original planner, intentionally retaining its full candidate recomputes."""
    by_id = {state.node_id: state for state in node_states}
    required_prerequisites = {
        edge.from_node_id
        for edge in edges
        if edge.from_node_id in by_id
        and by_id[edge.from_node_id].mastery < edge.min_mastery
    }
    pending_ids = {
        state.node_id
        for state in node_states
        if state.mastery < params.mastery_threshold
        or state.node_id in required_prerequisites
    }
    source_order = {state.node_id: index for index, state in enumerate(node_states)}
    projected = {state.node_id: state.mastery for state in node_states}
    prerequisites = {node_id: [] for node_id in pending_ids}
    for edge in edges:
        if edge.to_node_id in prerequisites:
            prerequisites[edge.to_node_id].append(edge)

    result = []
    remaining = set(pending_ids)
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
        current_states = [
            NodeState(
                node_id=state.node_id,
                mastery=projected[state.node_id],
                last_practiced_at=state.last_practiced_at,
                weight=state.weight,
                cluster_weight=state.cluster_weight,
                hours=state.hours,
            )
            for state in node_states
        ]
        baseline = expected_primary(current_states, task_weights, params)

        def priority(node_id: int) -> tuple[float, float, int]:
            candidate_states = [
                NodeState(
                    node_id=state.node_id,
                    mastery=(
                        max(state.mastery, params.attainable_mastery)
                        if state.node_id == node_id
                        else state.mastery
                    ),
                    last_practiced_at=state.last_practiced_at,
                    weight=state.weight,
                    cluster_weight=state.cluster_weight,
                    hours=state.hours,
                )
                for state in current_states
            ]
            gain = expected_primary(candidate_states, task_weights, params) - baseline
            state = by_id[node_id]
            return (
                -(gain / study_cost_hours(state, params)),
                -(state.weight * state.cluster_weight),
                source_order[node_id],
            )

        selected_id = min(available, key=priority)
        result.append(by_id[selected_id])
        remaining.remove(selected_id)
        projected[selected_id] = max(projected[selected_id], params.attainable_mastery)

    result.extend(state for state in node_states if state.node_id in remaining)
    return result


class MasteryEngineTests(SimpleTestCase):
    def test_correct_answer_increases_and_wrong_answer_decreases_mastery(self):
        self.assertGreater(bkt_update(50, True, 1, PARAMS), 50)
        self.assertLess(bkt_update(50, False, 1, PARAMS), 50)


class DecayEngineTests(SimpleTestCase):
    def test_mastery_decreases_over_time_after_grace_period(self):
        early = decayed_mastery(90, 15, PARAMS)
        late = decayed_mastery(90, 45, PARAMS)
        self.assertLess(late, early)

    def test_decay_accepts_a_per_topic_grace_period(self):
        self.assertEqual(decayed_mastery(90, 20, PARAMS, grace_days=28), 90)
        self.assertLess(decayed_mastery(90, 20, PARAMS, grace_days=7), 90)

    def test_adaptive_intervals_shrink_stretch_and_stay_bounded(self):
        failed = next_intervals(1, 0, PARAMS)
        successful = next_intervals(0, 1, PARAMS)
        self.assertTrue(all(a <= b for a, b in zip(failed, PARAMS.review_intervals_days)))
        self.assertTrue(all(a >= b for a, b in zip(successful, PARAMS.review_intervals_days)))
        minimum = next_intervals(20, 0, PARAMS)
        maximum = next_intervals(0, 20, PARAMS)
        self.assertTrue(all(interval == 1 for interval in minimum))
        self.assertTrue(all(interval <= 60 for interval in maximum))
        self.assertIn(60, maximum)


class ForecastEngineTests(SimpleTestCase):
    def test_simple_half_mastered_profile(self):
        states = [node(1, 100), node(2, 0)]
        tasks = [
            TaskWeight(1, (1,), 1, 3),
            TaskWeight(2, (2,), 1, 3),
        ]
        primary = expected_primary(states, tasks, PARAMS)
        self.assertAlmostEqual(primary, 16)
        self.assertEqual(scaled_score(primary, list(range(33))), 16)

    def test_irt_probability_is_monotonic_and_bounded(self):
        low = probability_correct(20, 3, PARAMS)
        high = probability_correct(80, 3, PARAMS)
        easy = probability_correct(50, 1, PARAMS)
        hard = probability_correct(50, 5, PARAMS)
        self.assertLess(low, high)
        self.assertGreater(easy, hard)
        self.assertTrue(all(0 <= value <= 1 for value in (low, high, easy, hard)))

    def test_expected_score_never_decreases_with_mastery(self):
        task = [TaskWeight(1, (1,), 2, 4)]
        self.assertLessEqual(
            expected_primary([node(1, 30)], task, PARAMS),
            expected_primary([node(1, 70)], task, PARAMS),
        )


class CeilingEngineTests(SimpleTestCase):
    def test_more_hours_never_lower_the_ceiling_profile(self):
        states = [node(1), node(2), node(3)]
        slow = simulate_ceiling(states, [], 14, 1, PARAMS)
        fast = simulate_ceiling(states, [], 14, 8, PARAMS)
        self.assertTrue(
            all(
                fast.mastery_profile[node_id] >= mastery
                for node_id, mastery in slow.mastery_profile.items()
            )
        )
        self.assertLessEqual(
            len(fast.unreachable_node_ids), len(slow.unreachable_node_ids)
        )

    def test_reserved_review_hours_reduce_learning_capacity(self):
        state = node(1)
        without_review = simulate_ceiling([state], [], 7, 2, PARAMS)
        with_review = simulate_ceiling(
            [state], [], 7, 2, PARAMS, reserved_hours=1
        )
        self.assertEqual(without_review.reachable_node_ids, (1,))
        self.assertEqual(with_review.unreachable_node_ids, (1,))

    def test_child_stays_unreachable_when_edge_threshold_cannot_be_reached(self):
        result = simulate_ceiling(
            [node(2, weight=10), node(1, mastery=55)],
            [EdgeDTO(from_node_id=1, to_node_id=2, min_mastery=90)],
            days_left=14,
            weekly_hours=20,
            params=PARAMS,
        )
        self.assertEqual(result.reachable_node_ids, (1,))
        self.assertEqual(result.unreachable_node_ids, (2,))

    def test_prerequisite_above_global_but_below_edge_threshold_is_studied_first(self):
        result = simulate_ceiling(
            [node(2, weight=10), node(1, mastery=75)],
            [EdgeDTO(from_node_id=1, to_node_id=2, min_mastery=80)],
            days_left=14,
            weekly_hours=20,
            params=PARAMS,
        )
        self.assertEqual(result.reachable_node_ids, (1, 2))


class PlannerEngineTests(SimpleTestCase):
    def test_incremental_planner_matches_original_algorithm_on_random_cases(self):
        rng = random.Random(20271011)
        practiced_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

        for case_number in range(200):
            node_count = rng.randint(5, 40)
            states = [
                NodeState(
                    node_id=node_id,
                    mastery=rng.uniform(0, 100),
                    last_practiced_at=practiced_at,
                    weight=rng.uniform(0, 5),
                    cluster_weight=rng.uniform(0, 3),
                    hours=rng.choice((0.0, rng.uniform(0.25, 8))),
                )
                for node_id in range(1, node_count + 1)
            ]
            edges = [
                EdgeDTO(from_id, to_id, rng.uniform(30, 95))
                for from_id in range(1, node_count)
                for to_id in range(from_id + 1, node_count + 1)
                if rng.random() < 0.06
            ]
            tasks = []
            if case_number % 10:
                for assignment_id in range(rng.randint(1, 25)):
                    task_node_ids = tuple(
                        rng.sample(
                            range(1, node_count + 1),
                            rng.randint(1, min(node_count, 8)),
                        )
                    )
                    task_node_weights = (
                        tuple(rng.uniform(-0.5, 3) for _ in task_node_ids)
                        if rng.random() < 0.7
                        else ()
                    )
                    tasks.append(
                        TaskWeight(
                            assignment_id=assignment_id,
                            node_ids=task_node_ids,
                            node_weights=task_node_weights,
                            max_score=rng.uniform(0, 5),
                            difficulty=rng.uniform(1, 5),
                            discrimination=rng.uniform(0.4, 2),
                        )
                    )
            params = replace(
                PARAMS,
                normalize_by_task_weights=bool(case_number % 2),
            )

            with self.subTest(case=case_number, tasks=len(tasks)):
                expected = reference_greedy_plan(states, edges, tasks, params)
                actual = greedy_plan(states, edges, tasks, params)
                self.assertEqual(actual, expected)

    def test_higher_score_gain_is_planned_first_and_order_is_stable(self):
        states = [node(1), node(2), node(3)]
        tasks = [
            TaskWeight(1, (1,), 1, 3),
            TaskWeight(2, (2,), 4, 3),
            TaskWeight(3, (3,), 1, 3),
        ]
        first = greedy_plan(states, [], tasks, PARAMS)
        second = greedy_plan(states, [], tasks, PARAMS)
        self.assertEqual([state.node_id for state in first], [2, 1, 3])
        self.assertEqual(first, second)

    def test_greedy_plan_keeps_prerequisite_first(self):
        ordered = greedy_plan(
            [node(2, weight=10), node(1)],
            [EdgeDTO(1, 2)],
            [TaskWeight(2, (2,), 10, 3), TaskWeight(1, (1,), 1, 3)],
            PARAMS,
        )
        self.assertEqual([state.node_id for state in ordered], [1, 2])

    def test_study_cost_is_lower_for_partly_mastered_topic(self):
        empty = node(1, mastery=0)
        partly = node(2, mastery=60)

        self.assertLess(
            study_cost_hours(partly, PARAMS),
            study_cost_hours(empty, PARAMS),
        )

    def test_prerequisites_precede_dependants(self):
        ordered = topological_order(
            [node(2, weight=10), node(1)],
            [EdgeDTO(from_node_id=1, to_node_id=2)],
        )
        self.assertEqual([state.node_id for state in ordered], [1, 2])

    def test_unsatisfied_edge_threshold_always_keeps_prerequisite_first(self):
        for threshold in (50, 80, 100):
            with self.subTest(threshold=threshold):
                ordered = topological_order(
                    [node(2, weight=10), node(1, mastery=threshold - 1)],
                    [EdgeDTO(1, 2, min_mastery=threshold)],
                )
                self.assertEqual([state.node_id for state in ordered], [1, 2])
