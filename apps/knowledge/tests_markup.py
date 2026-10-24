"""Integrity and loader tests for the unified EGE-2027 knowledge graph."""

from collections import Counter
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.content.models import AssignmentSkillTag
from apps.practice.tests import make_assignment

from .markup import MARKUP_ALIASES, MARKUP_SETS, ege2027
from .markup_loader import load_markup
from .models import KnowledgeDependency, KnowledgeNode, TopicCluster
from .services import would_create_cycle
from .tests import make_student


class MarkupIntegrityTests(TestCase):
    def test_counts_match_the_unified_graph(self):
        self.assertEqual(len(ege2027.CLUSTERS), 13)
        self.assertEqual(len(ege2027.SKILLS), 275)
        self.assertEqual(
            Counter(skill["node_type"] for skill in ege2027.SKILLS),
            {"atomic": 267, "group": 8},
        )
        self.assertEqual(len(ege2027.EDGES), 307)
        self.assertEqual(
            Counter(edge["kind"] for edge in ege2027.EDGES),
            {
                "prerequisite": 195,
                "supports": 110,
                "related": 2,
            },
        )

    def test_codes_parents_clusters_and_edges_are_valid(self):
        by_code = {skill["code"]: skill for skill in ege2027.SKILLS}
        cluster_titles = {cluster["title"] for cluster in ege2027.CLUSTERS}
        self.assertEqual(len(by_code), len(ege2027.SKILLS))
        parents = {skill.get("parent") for skill in ege2027.SKILLS}
        for skill in ege2027.SKILLS:
            self.assertIn(skill["cluster"], cluster_titles)
            parent_code = skill.get("parent")
            if parent_code:
                self.assertIn(parent_code, by_code)
                self.assertEqual(by_code[parent_code]["node_type"], "group")
                self.assertEqual(skill["node_type"], "atomic")
            if skill["node_type"] == "group":
                self.assertIn(skill["code"], parents)
                self.assertEqual(skill["ege_task_numbers"], [])

        pairs = set()
        groups = {
            skill["code"] for skill in ege2027.SKILLS
            if skill["node_type"] == "group"
        }
        for edge in ege2027.EDGES:
            pair = (edge["prerequisite"], edge["node"])
            self.assertNotIn(pair, pairs)
            pairs.add(pair)
            self.assertIn(edge["prerequisite"], by_code)
            self.assertIn(edge["node"], by_code)
            self.assertNotEqual(*pair)
            self.assertNotIn(edge["prerequisite"], groups)
            self.assertNotIn(edge["node"], groups)
            self.assertIn(edge["kind"], KnowledgeDependency.Kind.values)

    def test_prerequisite_edges_are_acyclic(self):
        gates = {}
        for edge in ege2027.EDGES:
            if edge["kind"] == KnowledgeDependency.Kind.PREREQUISITE:
                gates.setdefault(edge["node"], []).append(edge["prerequisite"])
        state = {}

        def visit(code):
            if state.get(code) == 2:
                return
            self.assertNotEqual(state.get(code), 1, f"цикл через {code}")
            state[code] = 1
            for prerequisite in gates.get(code, []):
                visit(prerequisite)
            state[code] = 2

        for code in gates:
            visit(code)

    def test_registry_and_aliases(self):
        self.assertEqual(MARKUP_SETS, {"ege2027": ege2027})
        self.assertEqual(
            MARKUP_ALIASES, {"ege13": "ege2027", "ege14": "ege2027"}
        )


class MarkupLoadTests(TestCase):
    def setUp(self):
        self.report = load_markup("ege2027")

    def test_fresh_load_and_idempotent_second_run(self):
        self.assertEqual(len(self.report.clusters_created), 13)
        self.assertEqual(len(self.report.created), 275)
        self.assertEqual(KnowledgeNode.objects.count(), 275)
        self.assertEqual(KnowledgeNode.objects.filter(node_type="group").count(), 8)
        self.assertEqual(KnowledgeDependency.objects.count(), 307)
        self.assertEqual(
            Counter(KnowledgeDependency.objects.values_list("kind", flat=True)),
            {
                "prerequisite": 195,
                "supports": 110,
                "related": 2,
            },
        )

        second = load_markup("ege2027")
        self.assertFalse(second.has_changes)
        self.assertEqual(second.unchanged, 275)
        self.assertEqual(second.hours_changed, 0)

    def test_skill_fields_come_from_each_markup_row(self):
        row = next(skill for skill in ege2027.SKILLS if skill["code"] == "SK-MA-0017")
        node = KnowledgeNode.objects.get(code=row["code"])
        self.assertEqual(node.cluster.title, row["cluster"])
        self.assertEqual(node.exam_part, row["exam_part"])
        self.assertEqual(node.ege_task_numbers, row["ege_task_numbers"])
        self.assertEqual(node.assessment_mode, KnowledgeNode.AssessmentMode.RUBRIC)
        self.assertEqual(node.layer, KnowledgeNode.Layer.SUBJECT)
        self.assertEqual(node.group_aggregation, KnowledgeNode.GroupAggregation.AVERAGE)

        formatting = KnowledgeNode.objects.get(code="SK-MA-0018")
        self.assertEqual(formatting.layer, KnowledgeNode.Layer.EXAM_READINESS)

    def test_cluster_updates_order_and_color_but_keeps_exam_weight(self):
        cluster = TopicCluster.objects.get(title=ege2027.CLUSTERS[0]["title"])
        cluster.order = 99
        cluster.color = "#000000"
        cluster.exam_weight = 4.25
        cluster.save()

        report = load_markup("ege2027")

        cluster.refresh_from_db()
        self.assertIn(cluster.title, report.clusters_updated)
        self.assertEqual(cluster.order, ege2027.CLUSTERS[0]["order"])
        self.assertEqual(cluster.color, ege2027.CLUSTERS[0]["color"])
        self.assertEqual(cluster.exam_weight, 4.25)

    def test_final_hours(self):
        self.assertAlmostEqual(
            KnowledgeNode.objects.get(code="SK-MA-0068").hours_estimate, 40 / 60,
            places=3,
        )
        self.assertAlmostEqual(
            KnowledgeNode.objects.get(code="SK-MA-0025").hours_estimate,
            32.5 / 60,
            places=3,
        )
        for code in ("SK-MA-0009", "SK-MA-0041"):
            self.assertEqual(KnowledgeNode.objects.get(code=code).hours_estimate, 0)
        self.assertEqual(KnowledgeNode.objects.get(code="SK-MA-0017").hours_estimate, 0)
        self.assertFalse(
            KnowledgeNode.objects.filter(node_type="group")
            .exclude(hours_estimate=0).exists()
        )
        self.assertFalse(load_markup("ege2027").has_changes)

    def test_embedded_flag_and_hours_are_loaded(self):
        embedded = KnowledgeNode.objects.get(code="SK-MA-0076")
        normal = KnowledgeNode.objects.get(code="SK-MA-0068")
        self.assertTrue(embedded.is_embedded)
        self.assertEqual(embedded.hours_estimate, 0)
        self.assertEqual(embedded.effective_hours, 0)
        self.assertFalse(normal.is_embedded)
        self.assertAlmostEqual(normal.hours_estimate, 40 / 60, places=3)

    def test_both_legacy_aliases_load_the_unified_set(self):
        for alias in ("ege13", "ege14"):
            with self.subTest(alias=alias):
                report = load_markup(alias)
                self.assertEqual(report.markup, "ege2027")
                self.assertFalse(report.has_changes)

    def test_legacy_nodes_move_update_and_cluster_is_removed(self):
        KnowledgeDependency.objects.all().delete()
        KnowledgeNode.objects.update(parent=None)
        KnowledgeNode.objects.all().delete()
        TopicCluster.objects.all().delete()
        legacy = TopicCluster.objects.create(title="Тригонометрия (задание 14)")
        old_0001 = KnowledgeNode.objects.create(
            code="SK-MA-0001", title="Старое название", cluster=legacy
        )
        old_0022 = KnowledgeNode.objects.create(
            code="SK-MA-0022",
            title="Преобразовывать sin 2t в произведение 2sin t cos t",
            cluster=legacy,
        )
        node_0010 = KnowledgeNode.objects.create(
            code="SK-MA-0010", title="Старое название", cluster=legacy
        )
        dependency = KnowledgeDependency.objects.create(
            prerequisite=old_0001, node=node_0010,
            kind=KnowledgeDependency.Kind.SUPPORTS, min_mastery=83,
        )

        report = load_markup("ege2027")

        self.assertEqual(KnowledgeNode.objects.filter(code="SK-MA-0001").count(), 1)
        self.assertEqual(KnowledgeNode.objects.filter(code="SK-MA-0022").count(), 1)
        old_0001.refresh_from_db()
        old_0022.refresh_from_db()
        dependency.refresh_from_db()
        self.assertEqual(old_0001.cluster.title, "Тригонометрия")
        self.assertEqual(old_0001.title, next(
            skill["title"] for skill in ege2027.SKILLS if skill["code"] == "SK-MA-0001"
        ))
        self.assertEqual(old_0022.title, next(
            skill["title"] for skill in ege2027.SKILLS if skill["code"] == "SK-MA-0022"
        ))
        self.assertEqual(dependency.kind, KnowledgeDependency.Kind.SUPPORTS)
        self.assertEqual(dependency.min_mastery, 83)
        self.assertFalse(TopicCluster.objects.filter(pk=legacy.pk).exists())
        self.assertIn(legacy.title, report.legacy_clusters_removed)

    def test_edge_scope_and_stale_markup_edge(self):
        cluster = TopicCluster.objects.create(title="Внешний раздел")
        external = KnowledgeNode.objects.create(code="EXTERNAL", title="External", cluster=cluster)
        first = KnowledgeNode.objects.get(code="SK-MA-0001")
        outside = KnowledgeDependency.objects.create(
            prerequisite=external, node=first, kind=KnowledgeDependency.Kind.RELATED,
            min_mastery=91,
        )
        wanted = {(edge["prerequisite"], edge["node"]) for edge in ege2027.EDGES}
        codes = [skill["code"] for skill in ege2027.SKILLS if skill["node_type"] == "atomic"]
        stale_pair = next(
            (left, right) for left in codes for right in codes
            if left != right and (left, right) not in wanted
        )
        stale = KnowledgeDependency.objects.create(
            prerequisite=KnowledgeNode.objects.get(code=stale_pair[0]),
            node=KnowledgeNode.objects.get(code=stale_pair[1]),
            kind=KnowledgeDependency.Kind.SUPPORTS,
        )

        report = load_markup("ege2027")

        self.assertEqual(report.edges_removed, 1)
        self.assertFalse(KnowledgeDependency.objects.filter(pk=stale.pk).exists())
        outside.refresh_from_db()
        self.assertEqual(outside.kind, KnowledgeDependency.Kind.RELATED)
        self.assertEqual(outside.min_mastery, 91)

    def test_edge_update_does_not_overwrite_min_mastery(self):
        edge = ege2027.EDGES[0]
        dependency = KnowledgeDependency.objects.get(
            prerequisite__code=edge["prerequisite"], node__code=edge["node"]
        )
        dependency.kind = next(
            kind for kind in KnowledgeDependency.Kind.values if kind != edge["kind"]
        )
        dependency.min_mastery = 42
        dependency.save()

        report = load_markup("ege2027")

        dependency.refresh_from_db()
        self.assertEqual(report.edges_updated, 1)
        self.assertEqual(dependency.kind, edge["kind"])
        self.assertEqual(dependency.min_mastery, 42)

    def test_soft_prerequisite_is_reconciled_to_prerequisite(self):
        edge = next(edge for edge in ege2027.EDGES if edge["kind"] == "prerequisite")
        dependency = KnowledgeDependency.objects.get(
            prerequisite__code=edge["prerequisite"], node__code=edge["node"]
        )
        KnowledgeDependency.objects.filter(pk=dependency.pk).update(
            kind=KnowledgeDependency.Kind.SOFT_PREREQUISITE
        )

        load_markup("ege2027")

        dependency.refresh_from_db()
        self.assertEqual(dependency.kind, KnowledgeDependency.Kind.PREREQUISITE)

    def test_invalid_edge_kind_is_rejected(self):
        original = ege2027.EDGES[0]["kind"]
        ege2027.EDGES[0]["kind"] = "mystery"
        try:
            with self.assertRaisesRegex(ValueError, "Неизвестный вид связи"):
                load_markup("ege2027")
        finally:
            ege2027.EDGES[0]["kind"] = original

    def test_dry_run_rolls_back_all_writes(self):
        KnowledgeNode.objects.filter(code="SK-MA-0001").update(title="Черновик")
        before = (
            TopicCluster.objects.count(), KnowledgeNode.objects.count(),
            KnowledgeDependency.objects.count(),
        )
        report = load_markup("ege2027", dry_run=True, prune=True)
        self.assertTrue(report.has_changes)
        self.assertEqual(KnowledgeNode.objects.get(code="SK-MA-0001").title, "Черновик")
        self.assertEqual(before, (
            TopicCluster.objects.count(), KnowledgeNode.objects.count(),
            KnowledgeDependency.objects.count(),
        ))

    def test_loaded_prerequisite_graph_is_acyclic(self):
        edge = next(
            edge for edge in ege2027.EDGES
            if edge["kind"] == KnowledgeDependency.Kind.PREREQUISITE
        )
        self.assertTrue(would_create_cycle(
            KnowledgeNode.objects.get(code=edge["prerequisite"]),
            KnowledgeNode.objects.get(code=edge["node"]),
        ))


class PruneTests(TestCase):
    def setUp(self):
        load_markup("ege2027")
        cluster = TopicCluster.objects.get(title=ege2027.CLUSTERS[0]["title"])
        self.free = KnowledgeNode.objects.create(code="STRAY-FREE", title="Free", cluster=cluster)
        self.held = KnowledgeNode.objects.create(code="STRAY-HELD", title="Held", cluster=cluster)
        from .services import set_mastery
        set_mastery(make_student("stray-student"), self.held, 50)

    def test_prune_deletes_free_and_keeps_student_history(self):
        report = load_markup("ege2027", prune=True)
        self.assertIn(self.free.code, report.removed)
        self.assertFalse(KnowledgeNode.objects.filter(pk=self.free.pk).exists())
        self.assertIn(self.held.code, report.blocked_orphans)
        self.assertTrue(KnowledgeNode.objects.filter(pk=self.held.pk).exists())

    def test_prune_keeps_assignment_references(self):
        make_assignment(self.free, answer="1")
        report = load_markup("ege2027", prune=True)
        self.assertIn(self.free.code, report.blocked_orphans)
        self.assertTrue(AssignmentSkillTag.objects.filter(node=self.free).exists())


class CommandTests(TestCase):
    def test_fresh_dry_run_reports_full_graph_and_writes_nothing(self):
        out = StringIO()
        call_command("load_markup", "--set", "ege2027", "--dry-run", stdout=out)
        output = out.getvalue()
        self.assertIn("Разметка «ege2027»", output)
        self.assertIn("разделы: создано 13, обновлено 0", output)
        self.assertIn("узлы: создано 275", output)
        self.assertIn("связи: создано 307", output)
        self.assertIn("Сухой прогон: ничего не изменено", output)
        self.assertFalse(KnowledgeNode.objects.exists())

    def test_command_supports_aliases_and_loads_final_hours(self):
        call_command("load_markup", "--set", "ege14", stdout=StringIO())
        self.assertAlmostEqual(
            KnowledgeNode.objects.get(code="SK-MA-0025").hours_estimate,
            32.5 / 60, places=3,
        )
        out = StringIO()
        call_command("load_markup", "--set", "ege13", stdout=out)
        self.assertIn("Разметка «ege2027»", out.getvalue())

    def test_unknown_set_is_refused(self):
        with self.assertRaises(CommandError):
            call_command("load_markup", "--set", "ege42", stdout=StringIO())
