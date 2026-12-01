from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.knowledge.tests import make_node, make_student
from apps.planning.models import StudyPlan, StudyPlanItem
from apps.planning.services import _fill_plan_items
from apps.practice.models import MistakeBacklogItem, ReviewSchedule
from apps.practice.services import backlog_state, daily_backlog
from apps.practice.tests import make_assignment
from apps.progress.services import build_parent_report
from apps.web.services import dashboard_context, practice_backlog_context


class BacklogBudgetTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.student = make_student(
            "backlog-budget",
            weekly_hours=8,
            exam_date=self.today + timedelta(days=120),
        )
        self.cluster = None
        self.review_sequence = 0

    def _due_reviews(self, count, *, student=None):
        student = student or self.student
        reviews = []
        for offset in range(count):
            index = self.review_sequence
            self.review_sequence += 1
            node = make_node(
                f"backlog-budget-{student.pk}-{index}",
                cluster=self.cluster,
                ege_task_numbers=[1],
                hours_estimate=0.5,
            )
            self.cluster = node.cluster
            assignment = make_assignment(node)
            item = MistakeBacklogItem.objects.create(
                student=student,
                assignment=assignment,
                node=node,
                status=MistakeBacklogItem.Status.IN_REVIEW,
                error_count=1 + index % 3,
            )
            reviews.append(
                ReviewSchedule.objects.create(
                    backlog_item=item,
                    interval_days=1,
                    due_date=self.today - timedelta(days=index % 3),
                )
            )
        return reviews

    def test_learning_phase_queue_uses_half_daily_budget_and_waits(self):
        self._due_reviews(20)

        queue = daily_backlog(self.student, self.today)

        self.assertGreaterEqual(len(queue["today"]), 2)
        self.assertLessEqual(queue["today_hours"], (8 / 7) * 0.5 + 1e-9)
        self.assertEqual(
            queue["waiting_count"], 20 - len(queue["today"])
        )
        self.assertIsNotNone(queue["waiting_days_estimate"])

    def test_final_phase_uses_seventy_percent(self):
        self._due_reviews(20)
        old_start = self.today - timedelta(days=240)
        self.student.exam_date = self.today + timedelta(days=7)
        self.student.save(update_fields=["exam_date"])

        with patch("apps.planning.services.preparation_start", return_value=old_start):
            queue = daily_backlog(self.student, self.today)

        self.assertGreater(queue["today_hours"], (8 / 7) * 0.5)
        self.assertLessEqual(queue["today_hours"], (8 / 7) * 0.7 + 1e-9)

    def test_backlog_reduces_topic_packing_and_empty_uses_full_budget(self):
        empty = make_student("empty-budget", weekly_hours=8)
        loaded = make_student("loaded-budget", weekly_hours=8)
        for index in range(20):
            make_node(
                f"packing-node-{index}",
                cluster=self.cluster,
                hours_estimate=0.5,
            )
        self._due_reviews(20, student=loaded)
        empty_plan = StudyPlan.objects.create(student=empty, target_score=80)
        loaded_plan = StudyPlan.objects.create(student=loaded, target_score=80)

        _fill_plan_items(empty, empty_plan, None)
        _fill_plan_items(loaded, loaded_plan, None)

        week_end = self.today + timedelta(days=6)
        empty_topics = empty_plan.items.filter(
            item_type=StudyPlanItem.ItemType.LESSON,
            due_date__lte=week_end,
        ).count()
        loaded_topics = loaded_plan.items.filter(
            item_type=StudyPlanItem.ItemType.LESSON,
            due_date__lte=week_end,
        ).count()
        self.assertGreater(empty_topics, loaded_topics)

    def test_state_light_calm_and_piling_with_extra_hours(self):
        self.assertEqual(backlog_state(self.student)["status"], "light")
        self._due_reviews(3)
        self.assertEqual(backlog_state(self.student)["status"], "calm")
        self._due_reviews(67)

        state = backlog_state(self.student)

        self.assertEqual(state["status"], "piling")
        self.assertGreater(state["days_to_clear"], 7)
        self.assertIn(state["extra_hours_hint"], range(1, 5))

    def test_dashboard_and_backlog_page_share_today_queue(self):
        self._due_reviews(20)

        dashboard = dashboard_context(self.student)
        backlog = practice_backlog_context(self.student)

        dashboard_ids = [row["id"] for row in dashboard["due_reviews"]]
        backlog_ids = [row["id"] for row in backlog["due_reviews"]]
        self.assertEqual(dashboard_ids, backlog_ids)
        self.assertEqual(
            dashboard["backlog_state"]["waiting"], backlog["waiting_count"]
        )

    def test_parent_risk_uses_piling_rule_and_plural(self):
        self._due_reviews(71)

        risks = build_parent_report(self.student).payload["risks"]

        risk = next(text for text in risks if text.startswith("Отработка копится:"))
        self.assertIn("задач ждут", risk)
        self.assertIn("при нынешнем темпе", risk)
        self.assertIn("дн", risk)
