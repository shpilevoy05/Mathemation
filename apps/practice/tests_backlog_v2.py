from datetime import timedelta
from importlib import import_module
from unittest.mock import patch

from django.apps import apps as django_apps
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from apps.content.models import Assignment, AssignmentSkillTag
from apps.knowledge.models import SkillMastery
from apps.knowledge.tests import make_node, make_student
from apps.practice.models import Attempt, MistakeBacklogItem, ReviewSchedule
from apps.practice.services import due_reviews, submit_attempt
from apps.practice.tasks import mark_missed_reviews


def tagged_assignment(nodes, *, answer="42", title="Задача N7 1", source_ref="N7-1"):
    assignment = Assignment.objects.create(
        title=title,
        statement="Найдите значение.",
        correct_answer=answer,
        exam_part=Assignment.Part.PART1,
        difficulty=3,
        source_ref=source_ref,
    )
    for node, weight in nodes:
        AssignmentSkillTag.objects.create(
            assignment=assignment, node=node, weight=weight
        )
    return assignment


class BacklogV2Tests(TestCase):
    def setUp(self):
        self.student = make_student("backlog-v2")
        first = make_node("v2-1", order=2)
        self.nodes = [
            first,
            make_node("v2-2", cluster=first.cluster, order=1),
            make_node("v2-3", cluster=first.cluster, order=3),
            make_node("v2-4", cluster=first.cluster, order=4),
        ]
        self.assignment = tagged_assignment(
            [(self.nodes[0], 0.8), (self.nodes[1], 0.8),
             (self.nodes[2], 0.5), (self.nodes[3], 0.2)]
        )

    def test_wrong_multitag_task_creates_one_card_and_one_ladder(self):
        submit_attempt(self.student, self.assignment, "wrong", Attempt.Context.LESSON)

        item = MistakeBacklogItem.objects.get()
        self.assertEqual(item.node, self.nodes[1])
        self.assertEqual(item.reviews.count(), 4)
        self.assertEqual(
            list(item.reviews.values_list("interval_days", flat=True)),
            [1, 3, 7, 30],
        )

    def test_repeat_wrong_increments_same_card_once(self):
        submit_attempt(self.student, self.assignment, "wrong", Attempt.Context.LESSON)
        submit_attempt(self.student, self.assignment, "wrong", Attempt.Context.LESSON)

        self.assertEqual(MistakeBacklogItem.objects.count(), 1)
        self.assertEqual(MistakeBacklogItem.objects.get().error_count, 2)
        self.assertEqual(ReviewSchedule.objects.count(), 4)

    @patch("apps.practice.services.reinsert_node")
    def test_reinsert_rule_is_checked_for_every_tagged_node(self, reinsert_node):
        for _ in range(3):
            submit_attempt(self.student, self.assignment, "wrong", Attempt.Context.LESSON)

        reinserted_ids = {call.args[1].pk for call in reinsert_node.call_args_list}
        self.assertEqual(reinserted_ids, {node.pk for node in self.nodes})

    def test_diagnostic_updates_mastery_without_card(self):
        submit_attempt(
            self.student, self.assignment, "wrong", Attempt.Context.DIAGNOSTIC,
            strict=False,
        )

        self.assertFalse(MistakeBacklogItem.objects.exists())
        self.assertEqual(
            SkillMastery.objects.filter(student=self.student).count(), 4
        )

    def test_mock_wrong_answer_creates_card(self):
        submit_attempt(
            self.student, self.assignment, "wrong", Attempt.Context.MOCK,
            strict=False,
        )
        self.assertEqual(MistakeBacklogItem.objects.count(), 1)

    def test_overdue_review_remains_pending_and_due(self):
        submit_attempt(self.student, self.assignment, "wrong", Attempt.Context.LESSON)
        review = ReviewSchedule.objects.first()
        review.due_date = timezone.localdate() - timedelta(days=5)
        review.save(update_fields=["due_date"])

        self.assertEqual(mark_missed_reviews(), 0)
        review.refresh_from_db()
        self.assertEqual(review.status, ReviewSchedule.Status.PENDING)
        self.assertIn(review, due_reviews(self.student))

    def test_stuck_card_repair_adds_pending_review_due_today(self):
        item = MistakeBacklogItem.objects.create(
            student=self.student,
            assignment=self.assignment,
            node=self.nodes[1],
            status=MistakeBacklogItem.Status.IN_REVIEW,
        )
        ReviewSchedule.objects.create(
            backlog_item=item,
            interval_days=7,
            due_date=timezone.localdate() - timedelta(days=2),
            status=ReviewSchedule.Status.MISSED,
        )

        migration = import_module(
            "apps.practice.migrations.0008_merge_backlog_and_repair_reviews"
        )
        migration.merge_backlog_and_repair_reviews(django_apps, None)

        repaired = item.reviews.get(status=ReviewSchedule.Status.PENDING)
        self.assertEqual(repaired.interval_days, 7)
        self.assertEqual(repaired.due_date, timezone.localdate())

    def test_later_steps_use_visible_sibling(self):
        sibling = tagged_assignment(
            [(self.nodes[1], 1.0)],
            answer="7",
            title="Задача N7 2",
            source_ref="N7-2",
        )
        submit_attempt(self.student, self.assignment, "wrong", Attempt.Context.LESSON)

        reviews = list(ReviewSchedule.objects.order_by("interval_days"))
        self.assertIsNone(reviews[0].assignment_id)
        self.assertTrue(all(review.assignment_id == sibling.pk for review in reviews[1:]))

    def test_later_steps_keep_null_without_sibling(self):
        isolated = make_node("isolated", cluster=self.nodes[0].cluster)
        assignment = tagged_assignment(
            [(isolated, 1.0)], title="Без пары", source_ref="X1-1"
        )
        submit_attempt(self.student, assignment, "wrong", Attempt.Context.LESSON)

        self.assertFalse(
            ReviewSchedule.objects.filter(
                backlog_item__assignment=assignment,
                assignment__isnull=False,
            ).exists()
        )

    def test_review_endpoint_checks_sibling_and_never_returns_answer(self):
        sibling = tagged_assignment(
            [(self.nodes[1], 1.0)], answer="7", title="Задача N7 2", source_ref="N7-2"
        )
        submit_attempt(self.student, self.assignment, "wrong", Attempt.Context.LESSON)
        review = ReviewSchedule.objects.filter(assignment=sibling).first()
        review.due_date = timezone.localdate()
        review.save(update_fields=["due_date"])
        self.client.force_login(self.student.user)

        due_response = self.client.get("/api/reviews/due/")
        self.assertEqual(due_response.status_code, 200)
        serialized = due_response.content.decode("utf-8")
        self.assertNotIn("correct_answer", serialized)
        response = self.client.post(
            f"/api/reviews/{review.pk}/complete/",
            {"answer": "7"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["is_correct"])
        self.assertEqual(
            Attempt.objects.filter(
                student=self.student,
                assignment=sibling,
                context=Attempt.Context.REVIEW,
                is_correct=True,
            ).count(),
            1,
        )
        self.assertNotIn("correct_answer", response.content.decode("utf-8"))


class BacklogMergeMigrationTests(TransactionTestCase):
    reset_sequences = True

    migrate_from = ("practice", "0007_backlog_v2_schema")
    migrate_to = ("practice", "0008_merge_backlog_and_repair_reviews")

    def setUp(self):
        super().setUp()
        self.executor = MigrationExecutor(connection)
        self.executor.migrate([self.migrate_from])
        self.old_apps = self.executor.loader.project_state([self.migrate_from]).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_duplicates_are_merged_and_reviews_cancelled_without_deletes(self):
        student = make_student("merge-student")
        primary = make_node("merge-primary", order=1)
        secondary = make_node("merge-secondary", cluster=primary.cluster, order=2)
        assignment = tagged_assignment(
            [(primary, 1.0), (secondary, 0.5)],
            answer="1",
            title="Merge",
            source_ref="MERGE-1",
        )
        survivor = MistakeBacklogItem.objects.create(
            student=student,
            assignment=assignment,
            node=secondary,
            status="in_review",
            error_count=2,
            error_type="unknown",
        )
        duplicate = MistakeBacklogItem.objects.create(
            student=student,
            assignment=assignment,
            node=primary,
            status="open",
            error_count=5,
            error_type="wrong_method",
        )
        ReviewSchedule.objects.create(
            backlog_item=duplicate,
            interval_days=3,
            due_date=timezone.localdate(),
            status="pending",
        )

        self.executor = MigrationExecutor(connection)
        self.executor.migrate([self.migrate_to])
        new_apps = self.executor.loader.project_state([self.migrate_to]).apps
        NewBacklog = new_apps.get_model("practice", "MistakeBacklogItem")
        NewReview = new_apps.get_model("practice", "ReviewSchedule")

        self.assertEqual(NewBacklog.objects.count(), 2)
        kept = NewBacklog.objects.get(pk=survivor.pk)
        merged = NewBacklog.objects.get(pk=duplicate.pk)
        self.assertEqual(kept.error_count, 5)
        self.assertEqual(kept.error_type, "wrong_method")
        self.assertEqual(kept.node_id, primary.pk)
        self.assertEqual(merged.status, "merged")
        self.assertEqual(
            NewReview.objects.get(backlog_item_id=duplicate.pk).status,
            "cancelled",
        )
