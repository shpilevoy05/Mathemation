from copy import deepcopy
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from apps.knowledge.markup.ege2027 import SKILLS
from apps.knowledge.markup_loader import load_markup
from apps.knowledge.models import KnowledgeNode

from .approved_wbs import approved_items
from .models import Assignment, AssignmentSkillTag
from .wbs_assignments import ASSIGNMENTS, normalize_answer
from .wbs_loader import validate_figure
from .wbs_task_bank import TASKS


class WBSAssignmentDataTests(SimpleTestCase):
    def test_bank_shape_ids_and_skill_codes(self):
        self.assertEqual(len(ASSIGNMENTS), 117)
        self.assertEqual(sum(item["ege_task"] == 7 for item in ASSIGNMENTS), 53)
        self.assertEqual(sum(item["ege_task"] == 8 for item in ASSIGNMENTS), 64)
        self.assertEqual(len({item["wbs_id"] for item in ASSIGNMENTS}), 117)

        known_codes = {skill["code"] for skill in SKILLS}
        referenced_codes = {
            skill["code"] for item in ASSIGNMENTS for skill in item["skills"]
        }
        self.assertEqual(referenced_codes - known_codes, set())

    def test_task_12_examples_keep_page_ids_and_use_task_12_skills(self):
        items = [item for item in approved_items() if item["ege_task"] == 12]
        expected_pages = [3, 4, 5, 7, *range(10, 22)]
        self.assertEqual(
            [item["wbs_id"] for item in items],
            [f"NOTE-N12-P{page:02d}" for page in expected_pages],
        )
        node_codes = {node["code"] for node in SKILLS if 12 in node["ege_task_numbers"]}
        for item in items:
            with self.subTest(source_ref=item["wbs_id"]):
                codes = [tag["code"] for tag in item["skills"]]
                self.assertTrue(codes)
                self.assertEqual(len(codes), len(set(codes)))
                self.assertLessEqual(set(codes), node_codes)
                self.assertTrue(item["reference_solution"])

    def test_answer_normalization(self):
        cases = {
            "11/2": "5,5",
            "−14/5": "-2,8",
            "−1 1/2": "-1,5",
            "−49": "-49",
            "0,65": "0,65",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(normalize_answer(source), expected)

    def test_non_terminating_fraction_fails_loudly(self):
        with self.assertRaisesRegex(ValueError, "1/3"):
            normalize_answer("1/3")

    def test_composed_bank_shape_ids_and_skill_codes(self):
        expected_counts = {1: 111, 2: 35, 3: 82, 4: 33, 5: 32, 9: 10,
                           10: 19, 11: 55, 12: 18}
        self.assertEqual(len(TASKS), 395)
        self.assertEqual(
            {number: sum(item["ege_task"] == number for item in TASKS)
             for number in expected_counts},
            expected_counts,
        )
        task_ids = {item["wbs_id"] for item in TASKS}
        self.assertEqual(len(task_ids), 395)
        self.assertTrue(task_ids.isdisjoint(item["wbs_id"] for item in ASSIGNMENTS))

        known_codes = {skill["code"] for skill in SKILLS}
        referenced_codes = {skill["code"] for item in TASKS for skill in item["skills"]}
        self.assertEqual(referenced_codes - known_codes, set())

    def test_all_composed_figures_are_valid(self):
        figures = [item["figure"] for item in TASKS if item["figure"] is not None]
        self.assertEqual(len(figures), 29)
        for figure in figures:
            validate_figure(figure)

    def test_figure_validation_accepts_supported_specs(self):
        validate_figure({"type": "grid", "points": {"A": [1, 2]}})
        validate_figure({
            "type": "function", "kind": "linear", "k": 2, "b": 1,
            "points": {"A": [3, 7]},
        })

    def test_figure_validation_rejects_unknown_type(self):
        with self.assertRaisesRegex(ValueError, "неизвестный тип"):
            validate_figure({"type": "chart"})

    def test_figure_validation_rejects_non_integer_grid_coordinate(self):
        with self.assertRaisesRegex(ValueError, "целые числа"):
            validate_figure({"type": "grid", "points": {"A": [1.5, 2]}})

    def test_figure_validation_rejects_point_off_function(self):
        with self.assertRaisesRegex(ValueError, "не лежит на функции"):
            validate_figure({
                "type": "function", "kind": "linear", "k": 2, "b": 1,
                "points": {"A": [3, 8]},
            })

    def test_dotted_answers_are_normalized(self):
        dotted = [item["answer"] for item in TASKS if "." in item["answer"]]
        self.assertGreater(len(dotted), 0)
        for answer in dotted:
            with self.subTest(answer=answer):
                self.assertNotIn(".", normalize_answer(answer))


class LoadWBSAssignmentsCommandTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        load_markup("ege2027")

    def test_creates_bank_with_answers_and_weights_then_is_idempotent(self):
        first_output = StringIO()
        call_command("load_wbs_assignments", stdout=first_output)

        assignments = list(
            Assignment.objects.exclude(source_ref="")
            .prefetch_related("skill_tags__node")
            .order_by("source_ref")
        )
        self.assertEqual(len(assignments), 528)
        self.assertIn("создано 528", first_output.getvalue())
        for number in range(1, 13):
            self.assertIn(f"№{number}:", first_output.getvalue())
        for assignment in assignments:
            with self.subTest(source_ref=assignment.source_ref):
                self.assertIs(assignment.check_answer(assignment.correct_answer), True)

        fraction_task = Assignment.objects.get(source_ref="TASK-N7-003")
        self.assertEqual(fraction_task.correct_answer, "5,5")
        self.assertIs(fraction_task.check_answer("5.5"), True)
        self.assertIs(fraction_task.check_answer("11/2"), True)

        source_by_id = {item["wbs_id"]: item for item in approved_items()}
        for assignment in assignments:
            expected = {}
            for skill in source_by_id[assignment.source_ref]["skills"]:
                weight = 1.0 if skill["role"] == "primary_step" else 0.5
                expected[skill["code"]] = max(expected.get(skill["code"], 0), weight)
            actual = {tag.node.code: tag.weight for tag in assignment.skill_tags.all()}
            self.assertEqual(actual, expected)
            self.assertEqual(
                assignment.reference_solution,
                source_by_id[assignment.source_ref].get("reference_solution", ""),
            )

        counts = (Assignment.objects.count(), AssignmentSkillTag.objects.count())
        second_output = StringIO()
        call_command("load_wbs_assignments", stdout=second_output)
        self.assertEqual(counts, (Assignment.objects.count(), AssignmentSkillTag.objects.count()))
        self.assertIn("без изменений 528", second_output.getvalue())

        figure_task = next(item for item in TASKS if item["figure"] is not None)
        self.assertEqual(
            Assignment.objects.get(source_ref=figure_task["wbs_id"]).figure,
            figure_task["figure"],
        )

        dotted_task = next(item for item in TASKS if "." in item["answer"])
        stored = Assignment.objects.get(source_ref=dotted_task["wbs_id"])
        self.assertEqual(stored.correct_answer, normalize_answer(dotted_task["answer"]))
        self.assertIs(stored.check_answer(stored.correct_answer), True)

    def test_reload_removes_subtype_hint_and_disables_figure_tasks_in_arena(self):
        call_command("load_wbs_assignments", stdout=StringIO())
        source_items = approved_items()
        titled_item = next(
            item for item in source_items if item.get("family") and item.get("subtype")
        )
        titled = Assignment.objects.get(source_ref=titled_item["wbs_id"])
        self.assertEqual(titled.title, f"№{titled_item['ege_task']}. {titled_item['family']}")
        self.assertNotIn(str(titled_item["subtype"]), titled.title)

        titled.title = (
            f"№{titled_item['ege_task']}. {titled_item['family']}: "
            f"{titled_item['subtype']}"
        )
        titled.save(update_fields=["title"])
        figure_assignment = Assignment.objects.exclude(figure={}).first()
        figure_assignment.arena_enabled = True
        figure_assignment.save(update_fields=["arena_enabled"])
        plain_assignment = Assignment.objects.filter(figure={}).exclude(
            pk=titled.pk
        ).first()
        plain_assignment.arena_enabled = False
        plain_assignment.save(update_fields=["arena_enabled"])

        call_command("load_wbs_assignments", stdout=StringIO())

        titled.refresh_from_db()
        figure_assignment.refresh_from_db()
        plain_assignment.refresh_from_db()
        self.assertEqual(titled.title, f"№{titled_item['ege_task']}. {titled_item['family']}")
        self.assertFalse(figure_assignment.arena_enabled)
        self.assertFalse(plain_assignment.arena_enabled)

    def test_removes_tags_no_longer_listed(self):
        call_command("load_wbs_assignments", stdout=StringIO())
        assignment = Assignment.objects.get(source_ref="TASK-N7-001")
        extra_node = KnowledgeNode.objects.exclude(
            pk__in=assignment.skill_tags.values("node_id")
        ).first()
        AssignmentSkillTag.objects.create(assignment=assignment, node=extra_node, weight=0.5)

        call_command("load_wbs_assignments", stdout=StringIO())

        self.assertFalse(
            AssignmentSkillTag.objects.filter(assignment=assignment, node=extra_node).exists()
        )

    def test_missing_node_is_reported_before_any_write(self):
        broken = deepcopy(ASSIGNMENTS[0])
        broken["skills"] = [
            *broken["skills"],
            {"code": "SK-MA-MISSING", "role": "supporting_step", "count": 1},
        ]
        before = (Assignment.objects.count(), AssignmentSkillTag.objects.count())

        with patch("apps.content.wbs_loader.approved_items", return_value=[broken]):
            with self.assertRaisesRegex(CommandError, "SK-MA-MISSING"):
                call_command("load_wbs_assignments", stdout=StringIO())

        self.assertEqual(before, (Assignment.objects.count(), AssignmentSkillTag.objects.count()))

    def test_dry_run_writes_nothing(self):
        output = StringIO()
        before = (Assignment.objects.count(), AssignmentSkillTag.objects.count())

        call_command("load_wbs_assignments", "--dry-run", stdout=output)

        self.assertEqual(before, (Assignment.objects.count(), AssignmentSkillTag.objects.count()))
        self.assertIn("Сухой прогон: изменения не сохранены", output.getvalue())
