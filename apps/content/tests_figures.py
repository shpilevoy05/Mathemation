from xml.etree import ElementTree as ET
import re

from django.test import SimpleTestCase, TestCase
from django.utils.safestring import SafeString

from .figures import CELL, MARGIN, SVG_NS, _coords, _function_bounds, render_figure
from .models import Assignment
from .wbs_task_bank import TASKS


class FigureRenderingTests(SimpleTestCase):
    def test_all_bank_figures_render_as_safe_well_formed_xml(self):
        figures = [item["figure"] for item in TASKS if item["figure"]]
        self.assertEqual(len(figures), 29)
        for figure in figures:
            with self.subTest(kind=figure.get("kind", "grid")):
                svg = render_figure(figure)
                root = ET.fromstring(svg)
                self.assertEqual(root.tag, f"{{{SVG_NS}}}svg")
                self.assertNotIn("<script", svg.lower())
                for label in (figure.get("points") or figure.get("vectors") or {}):
                    self.assertIn(label, "".join(root.itertext()))

    def test_text_is_escaped(self):
        svg = render_figure({
            "type": "grid",
            "points": {
                "<script>alert(1)</script>": [0, 0],
                '\"><img onerror=x>': [1, 1],
            },
        })
        ET.fromstring(svg)
        self.assertNotIn("<script", svg.lower())
        self.assertIn("&lt;script&gt;", svg)
        self.assertNotIn("<img", svg.lower())
        self.assertNotRegex(svg.lower(), r"<[^>]+\sonerror\s*=")
        self.assertFalse(
            any("onerror" in node.attrib for node in ET.fromstring(svg).iter())
        )

    def test_vector_markers_are_unique_per_svg(self):
        spec = {"type": "grid", "vectors": {"a": [1, 2]}}
        first = ET.fromstring(render_figure(spec))
        second = ET.fromstring(render_figure(spec))
        first_ids = {node.attrib["id"] for node in first.iter() if "id" in node.attrib}
        second_ids = {node.attrib["id"] for node in second.iter() if "id" in node.attrib}
        self.assertTrue(first_ids)
        self.assertTrue(first_ids.isdisjoint(second_ids))
        for marker in first.findall(f".//{{{SVG_NS}}}marker"):
            self.assertEqual(marker.attrib["markerUnits"], "userSpaceOnUse")
            self.assertEqual(marker.attrib["markerWidth"], "9")
            self.assertEqual(marker.attrib["markerHeight"], "9")
            self.assertEqual(marker.attrib["refX"], "9")

    def test_axis_and_point_labels_have_margin_and_do_not_cover_axes(self):
        spec = {
            "type": "function",
            "kind": "sqrt",
            "a": -1.73205081,
            "shift": 0,
            "c": 1,
            "points": {"A": [0, 1], "B": [3, -2]},
        }
        bounds = _function_bounds(spec)
        root = ET.fromstring(render_figure(spec))
        view_x, view_y, view_width, view_height = map(
            float, root.attrib["viewBox"].split()
        )
        self.assertEqual(view_x, -MARGIN)
        self.assertEqual(view_y, -MARGIN)

        texts = list(root.findall(f".//{{{SVG_NS}}}text"))
        for axis_name in ("x", "y"):
            label = next(node for node in texts if node.text == axis_name)
            self.assertGreaterEqual(float(label.attrib["x"]), view_x)
            self.assertLessEqual(float(label.attrib["x"]), view_x + view_width)
            self.assertGreaterEqual(float(label.attrib["y"]), view_y)
            self.assertLessEqual(float(label.attrib["y"]), view_y + view_height)

        zero_x, zero_y = _coords(0, 0, bounds)
        point_label = next(
            node
            for node in texts
            if node.attrib.get("class") == "fig-label" and node.text == "A"
        )
        point_x, point_y = _coords(0, 1, bounds)
        self.assertGreaterEqual(abs(float(point_label.attrib["x"]) - zero_x), 9)
        self.assertGreaterEqual(abs(float(point_label.attrib["y"]) - zero_y), 9)
        self.assertGreater(float(point_label.attrib["x"]), point_x)
        self.assertLess(float(point_label.attrib["y"]), point_y)

    def test_hyperbola_is_split_at_discontinuity(self):
        spec = {
            "type": "function", "kind": "hyperbola", "k": 3, "shift": 0,
            "c": 1, "points": {"A": [3, 2], "B": [-3, 0]},
        }
        root = ET.fromstring(render_figure(spec))
        paths = root.findall(f".//{{{SVG_NS}}}path[@class='fig-curve']")
        self.assertGreaterEqual(len(paths), 2)

    def test_sqrt_and_log_paths_stay_in_their_domains(self):
        cases = [
            ({"type": "function", "kind": "sqrt", "a": 1, "shift": 2, "c": 0,
              "points": {"A": [-2, 0]}}, -2),
            ({"type": "function", "kind": "log", "base": 2, "shift": 2, "c": 0,
              "points": {"A": [-1, 0]}}, -2),
        ]
        for spec, boundary in cases:
            with self.subTest(kind=spec["kind"]):
                root = ET.fromstring(render_figure(spec))
                paths = root.findall(f".//{{{SVG_NS}}}path[@class='fig-curve']")
                self.assertTrue(paths)
                x_min = _function_bounds(spec)[0]
                boundary_px = (boundary - x_min) * CELL
                rendered_x = []
                for path in paths:
                    numbers = [
                        float(value)
                        for value in re.findall(r"-?\d+(?:\.\d+)?", path.attrib["d"])
                    ]
                    rendered_x.extend(numbers[0::2])
                self.assertTrue(rendered_x)
                self.assertGreaterEqual(min(rendered_x), boundary_px - 0.01)
                if spec["kind"] == "log":
                    self.assertGreater(min(rendered_x), boundary_px)


class AssignmentFigureTests(TestCase):
    def test_figure_svg_is_cached_safe_string_and_empty_without_spec(self):
        assignment = Assignment(figure={"type": "grid", "points": {"A": [0, 0]}})
        rendered = assignment.figure_svg
        self.assertIsInstance(rendered, SafeString)
        self.assertIs(rendered, assignment.figure_svg)
        self.assertEqual(Assignment(figure={}).figure_svg, "")
