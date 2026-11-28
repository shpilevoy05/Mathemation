from collections import Counter, defaultdict, deque

from django.test import SimpleTestCase

from apps.knowledge.markup.ege2027 import CLUSTERS, EDGES, SKILLS
from apps.knowledge.time_estimates import SKILL_MINUTES, TOPICS, skill_hours


class Ege2027DataTests(SimpleTestCase):
    def setUp(self):
        self.nodes_by_code = {node["code"]: node for node in SKILLS}
        self.group_codes = {
            node["code"] for node in SKILLS if node["node_type"] == "group"
        }
        self.atomic_codes = {
            node["code"] for node in SKILLS if node["node_type"] == "atomic"
        }

    def test_expected_data_counts(self):
        self.assertEqual(len(SKILLS), 288)
        self.assertEqual(len(self.group_codes), 8)
        self.assertEqual(len(CLUSTERS), 13)
        self.assertEqual(len(EDGES), 325)
        self.assertEqual(
            Counter(edge["kind"] for edge in EDGES),
            {
                "prerequisite": 198,
                "supports": 125,
                "related": 2,
            },
        )

    def test_codes_are_unique(self):
        self.assertEqual(len(self.nodes_by_code), len(SKILLS))

    def test_parent_hierarchy(self):
        for node in SKILLS:
            parent = node["parent"]
            if node["node_type"] == "group":
                self.assertEqual(parent, "", node["code"])
                self.assertEqual(node["ege_task_numbers"], [], node["code"])
            elif parent:
                self.assertIn(parent, self.nodes_by_code, node["code"])
                self.assertEqual(
                    self.nodes_by_code[parent]["node_type"], "group", node["code"]
                )

    def test_every_skill_uses_a_declared_cluster(self):
        cluster_titles = {cluster["title"] for cluster in CLUSTERS}
        for node in SKILLS:
            self.assertIn(node["cluster"], cluster_titles, node["code"])

    def test_edges_join_atomic_skills_without_self_edges(self):
        for edge in EDGES:
            source = edge["prerequisite"]
            target = edge["node"]
            self.assertIn(source, self.nodes_by_code, edge)
            self.assertIn(target, self.nodes_by_code, edge)
            self.assertNotEqual(source, target, edge)
            self.assertIn(source, self.atomic_codes, edge)
            self.assertIn(target, self.atomic_codes, edge)

    def test_directed_edges_are_acyclic(self):
        directed_kinds = {"prerequisite", "supports"}
        outgoing = defaultdict(list)
        indegree = dict.fromkeys(self.atomic_codes, 0)
        for edge in EDGES:
            if edge["kind"] not in directed_kinds:
                continue
            source = edge["prerequisite"]
            target = edge["node"]
            outgoing[source].append(target)
            indegree[target] += 1

        queue = deque(code for code, count in indegree.items() if count == 0)
        visited = 0
        while queue:
            source = queue.popleft()
            visited += 1
            for target in outgoing[source]:
                indegree[target] -= 1
                if indegree[target] == 0:
                    queue.append(target)

        self.assertEqual(visited, len(self.atomic_codes))

    def test_task_coverage_counts(self):
        counts = Counter(
            task_number
            for node in SKILLS
            for task_number in node["ege_task_numbers"]
        )
        self.assertEqual(
            counts,
            {
                1: 49,
                2: 23,
                3: 51,
                4: 18,
                5: 26,
                6: 35,
                7: 33,
                8: 24,
                9: 34,
                10: 30,
                11: 37,
                12: 34,
                13: 53,
            },
        )

    def test_topics_map_each_timed_skill_once(self):
        self.assertEqual(len(TOPICS), 160)
        mapped_codes = [code for row in TOPICS for code in row["skills"]]
        self.assertEqual(len(mapped_codes), 256)
        self.assertEqual(len(mapped_codes), len(set(mapped_codes)))
        for code in mapped_codes:
            self.assertIn(code, self.nodes_by_code)
            self.assertEqual(self.nodes_by_code[code]["node_type"], "atomic", code)

    def test_skill_hour_totals(self):
        self.assertEqual(len(SKILL_MINUTES), 256)
        self.assertEqual(sum(SKILL_MINUTES.values()), 10695)
        self.assertEqual(set(skill_hours()), set(SKILL_MINUTES))

    def test_methodist_regressions(self):
        embedded = self.nodes_by_code["SK-MA-0076"]
        self.assertTrue(embedded["embedded"])
        self.assertNotIn("SK-MA-0076", SKILL_MINUTES)
        self.assertIn(9, self.nodes_by_code["SK-MA-0275"]["ege_task_numbers"])
        self.assertIn(7, self.nodes_by_code["SK-MA-0276"]["ege_task_numbers"])
        self.assertEqual(
            self.nodes_by_code["SK-MA-0069"]["title"],
            "Раскрывать квадрат суммы или разности двух выражений",
        )
        self.assertEqual(
            self.nodes_by_code["SK-MA-0071"]["title"],
            "Решать уравнение √B(x)=C(x) возведением в квадрат",
        )
        edge = next(
            edge for edge in EDGES
            if edge["prerequisite"] == "SK-MA-0001" and edge["node"] == "SK-MA-0010"
        )
        self.assertEqual(edge["kind"], "supports")

    def test_task_12_approved_skills_use_the_v04_budgets(self):
        task_12_codes = {
            node["code"] for node in SKILLS if 12 in node["ege_task_numbers"]
        }
        self.assertEqual(len(task_12_codes), 34)
        new_codes = {f"SK-MA-{number:04d}" for number in range(277, 290)}
        self.assertTrue(new_codes <= task_12_codes)
        self.assertTrue(new_codes <= SKILL_MINUTES.keys())
        self.assertEqual(
            [SKILL_MINUTES[code] for code in sorted(new_codes)],
            [40, 40, 40, 65, 40, 40, 32.5, 40, 65, 30, 40, 40, 65],
        )
        self.assertEqual(SKILL_MINUTES["SK-MA-0151"] + SKILL_MINUTES["SK-MA-0283"], 65)
        self.assertEqual(sum(SKILL_MINUTES[code] for code in (
            "SK-MA-0165", "SK-MA-0166", "SK-MA-0286",
        )), 90)
