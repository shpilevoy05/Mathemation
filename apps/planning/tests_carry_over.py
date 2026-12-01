from collections import Counter
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from apps.knowledge.tests import make_node, make_student

from .models import PlanChangeLog, StudyPlan, StudyPlanItem
from .schedule import _plan_entries
from .services import (
    _carry_over_description,
    carry_over_overdue,
    reprioritize_plan,
)


class BoundedCarryOverTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.monday = self.today - timedelta(days=self.today.weekday())
        self.student = make_student("bounded-carry")
        self.student.weekly_hours = 6
        self.student.exam_date = self.monday + timedelta(days=90)
        self.student.save(update_fields=["weekly_hours", "exam_date"])
        self.plan = StudyPlan.objects.create(
            student=self.student, target_score=self.student.target_score
        )

    def _review(self, slug, due_date, order, origin=StudyPlanItem.Origin.PLAN):
        return StudyPlanItem.objects.create(
            plan=self.plan,
            node=make_node(slug),
            item_type=StudyPlanItem.ItemType.REVIEW,
            due_date=due_date,
            order=order,
            origin=origin,
        )

    def test_three_missed_days_are_spread_within_daily_budget_in_order(self):
        items = [
            self._review(
                f"spread-{index}",
                self.monday - timedelta(days=3 - index) if index < 3
                else self.monday + timedelta(days=index - 3),
                index,
            )
            for index in range(6)
        ]

        carry_over_overdue(self.student, on_date=self.monday)

        for item in items:
            item.refresh_from_db()
        self.assertEqual(
            [item.due_date for item in items],
            [self.monday + timedelta(days=index) for index in range(6)],
        )
        self.assertEqual([item.order for item in items], list(range(6)))

    def test_urgent_and_manual_are_first_and_never_removed(self):
        plan_item = self._review("priority-plan", self.monday - timedelta(days=1), 0)
        manual = self._review(
            "priority-manual", self.monday + timedelta(days=2), 2,
            StudyPlanItem.Origin.MANUAL,
        )
        urgent = StudyPlanItem.objects.create(
            plan=self.plan,
            item_type=StudyPlanItem.ItemType.MOCK,
            due_date=self.monday - timedelta(days=1),
            order=3,
            origin=StudyPlanItem.Origin.URGENT,
        )

        carry_over_overdue(self.student, on_date=self.monday)

        urgent.refresh_from_db()
        manual.refresh_from_db()
        plan_item.refresh_from_db()
        self.assertEqual(urgent.due_date, self.monday)
        self.assertIsNotNone(manual.due_date)
        self.assertIsNotNone(plan_item.due_date)
        self.assertLessEqual(urgent.due_date, manual.due_date)
        self.assertLessEqual(manual.due_date, plan_item.due_date)

    def test_plan_overflow_returns_through_normal_reprioritization(self):
        nodes = [make_node(f"overflow-{index}") for index in range(9)]
        for index, node in enumerate(nodes):
            StudyPlanItem.objects.create(
                plan=self.plan,
                node=node,
                item_type=StudyPlanItem.ItemType.LESSON,
                due_date=self.monday - timedelta(days=1),
                order=index,
            )

        carry_over_overdue(self.student, on_date=self.monday)
        overflow_node_ids = set(
            self.plan.items.filter(due_date__isnull=True).values_list("node_id", flat=True)
        )
        self.assertTrue(overflow_node_ids)

        with self.settings(PLAN_MOCK_FIRST_DAYS=1000):
            reprioritize_plan(self.student)

        self.assertFalse(self.plan.items.filter(due_date__isnull=True).exists())
        self.assertFalse(
            overflow_node_ids
            - set(self.plan.items.values_list("node_id", flat=True))
        )
        self.assertTrue(
            self.plan.items.filter(
                node_id__in=overflow_node_ids,
                due_date__gt=self.monday + timedelta(days=6),
            ).exists()
        )

    def test_scheduled_mock_is_kept(self):
        mock = StudyPlanItem.objects.create(
            plan=self.plan,
            item_type=StudyPlanItem.ItemType.MOCK,
            due_date=self.monday - timedelta(days=2),
            order=0,
        )

        carry_over_overdue(self.student, on_date=self.monday)

        mock.refresh_from_db()
        self.assertIsNotNone(mock.due_date)
        self.assertGreaterEqual(mock.due_date, self.monday)

    def test_carried_from_is_set_once_and_exposed_in_schedule(self):
        original = self.monday - timedelta(days=2)
        item = self._review("carry-history", original, 0)

        carry_over_overdue(self.student, on_date=self.monday)
        carry_over_overdue(self.student, on_date=self.monday + timedelta(days=1))

        item.refresh_from_db()
        self.assertEqual(item.carried_from, original)
        entries = _plan_entries(
            self.student, self.monday, self.monday + timedelta(days=6)
        )
        entry = next(
            entry for day_entries in entries.values() for entry in day_entries
            if entry.plan_item_id == item.id
        )
        self.assertEqual(entry.as_dict()["carried_from"], original)

    def test_one_change_log_and_none_for_noop(self):
        self._review("carry-log", self.monday - timedelta(days=1), 0)

        carry_over_overdue(self.student, on_date=self.monday)
        carry_over_overdue(self.student, on_date=self.monday)

        changes = PlanChangeLog.objects.filter(
            plan=self.plan, reason=PlanChangeLog.Reason.CARRY_OVER
        )
        self.assertEqual(changes.count(), 1)
        self.assertEqual(
            changes.get().description,
            "Пропущен 1 пункт — все расставил на эту неделю.",
        )

    def test_qa_sized_backlog_stays_bounded_after_nightly_sequence(self):
        self.student.weekly_hours = 8
        self.student.save(update_fields=["weekly_hours"])
        node_ids = set()
        order = 0
        for index in range(30):
            node = make_node(f"qa-backlog-{index}", hours_estimate=0.5)
            node_ids.add(node.id)
            due = self.monday - timedelta(days=3 - index % 3)
            for item_type in (
                StudyPlanItem.ItemType.LESSON,
                StudyPlanItem.ItemType.PRACTICE,
            ):
                StudyPlanItem.objects.create(
                    plan=self.plan,
                    node=node,
                    item_type=item_type,
                    due_date=due,
                    order=order,
                )
                order += 1

        before = Counter(
            self.plan.items.values_list("due_date", flat=True)
        )
        with self.settings(PLAN_MOCK_FIRST_DAYS=1000), patch(
            "apps.planning.services.timezone.localdate", return_value=self.monday
        ):
            carry_over_overdue(self.student, on_date=self.monday)
            reprioritize_plan(self.student)

        horizon_end = self.monday + timedelta(days=20)
        after = Counter(
            self.plan.items.filter(
                status=StudyPlanItem.Status.PENDING,
                due_date__range=(self.monday, horizon_end),
            ).values_list("due_date", flat=True)
        )
        max_items_that_fit = int((self.student.weekly_hours / 7) // 0.5) * 2
        self.assertEqual(sorted(before.values()), [20, 20, 20])
        self.assertEqual(
            [after[self.monday + timedelta(days=offset)] for offset in range(14)],
            [4, 4, 4, 4, 4, 4, 4, 6, 6, 4, 4, 4, 4, 4],
        )
        self.assertLessEqual(max(after.values()), max_items_that_fit + 2)
        self.assertGreater(max(before.values()), max(after.values()))
        self.assertFalse(
            node_ids - set(self.plan.items.values_list("node_id", flat=True))
        )

    def test_carry_over_message_declines_counts(self):
        cases = {
            1: "Пропущен 1 пункт: 0 расставил на эту неделю, 1 вернётся в план следующих недель.",
            2: "Пропущено 2 пункта: 0 расставил на эту неделю, 2 вернутся в план следующих недель.",
            5: "Пропущено 5 пунктов: 0 расставил на эту неделю, 5 вернутся в план следующих недель.",
            21: "Пропущен 21 пункт: 0 расставил на эту неделю, 21 вернётся в план следующих недель.",
        }
        for count, expected in cases.items():
            with self.subTest(count=count):
                self.assertEqual(_carry_over_description(count, 0, count), expected)
        self.assertEqual(
            _carry_over_description(3, 3, 0),
            "Пропущено 3 пункта — все расставил на эту неделю.",
        )

    def test_showcase_and_long_absence_are_not_carried(self):
        item = self._review("carry-skip", self.monday - timedelta(days=1), 0)
        self.student.is_showcase = True
        self.student.save(update_fields=["is_showcase"])
        self.assertEqual(carry_over_overdue(self.student, on_date=self.monday), 0)
        self.student.is_showcase = False
        self.student.save(update_fields=["is_showcase"])
        StudyPlan.objects.filter(pk=self.plan.pk).update(
            created_at=timezone.now() - timedelta(days=settings.INACTIVITY_REBUILD_DAYS + 1)
        )

        self.assertEqual(carry_over_overdue(self.student, on_date=self.monday), 0)
        item.refresh_from_db()
        self.assertLess(item.due_date, self.monday)


class BeatTimezoneTests(TestCase):
    def test_crontabs_are_moscow_local_and_preserve_absolute_times(self):
        expected = {
            "refresh-showcase-daily": ({6}, {40}),
            "social-agent-plan-week": ({23}, {0}),
            "generate-weekly-quests": ({8}, {0}),
            "apply-decay-daily": ({6}, {0}),
            "mark-missed-reviews-daily": ({6}, {30}),
            "detect-inactivity-daily": ({7}, {0}),
            "refresh-plans-daily": ({0}, {10}),
            "expire-subscriptions-daily": ({5}, {0}),
            "rotate-leagues-daily": ({3}, {10}),
            "weekly-parent-reports": ({11}, {0}),
        }
        self.assertEqual(settings.CELERY_TIMEZONE, settings.TIME_ZONE)
        for name, (hours, minutes) in expected.items():
            schedule = settings.CELERY_BEAT_SCHEDULE[name]["schedule"]
            self.assertEqual(schedule.hour, hours)
            self.assertEqual(schedule.minute, minutes)
