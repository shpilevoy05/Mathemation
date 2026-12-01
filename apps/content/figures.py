"""Safe SVG rendering for validated assignment figure specifications."""

from __future__ import annotations

import math
from uuid import uuid4
from xml.etree import ElementTree as ET


CELL = 24
MARGIN = 18
SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)


def _tag(name: str) -> str:
    return f"{{{SVG_NS}}}{name}"


def _element(parent, name: str, **attributes):
    rendered = {
        ("class" if key == "class_" else key.replace("_", "-")): str(value)
        for key, value in attributes.items()
    }
    return ET.SubElement(parent, _tag(name), rendered)


def _bounded_range(values: list[float], *, include_origin: bool = True) -> tuple[int, int]:
    """Return an integer range with a cell of breathing room and at most 16 cells."""
    data = list(values) or [-1.0, 1.0]
    if include_origin:
        data.extend((-1.0, 1.0))
    lower = math.floor(min(data)) - 1
    upper = math.ceil(max(data)) + 1
    if upper - lower <= 16:
        return lower, upper
    center = (min(data) + max(data)) / 2
    lower = math.floor(center - 8)
    return lower, lower + 16


def _coords(x: float, y: float, bounds: tuple[int, int, int, int]) -> tuple[float, float]:
    x_min, _x_max, _y_min, y_max = bounds
    return (x - x_min) * CELL, (y_max - y) * CELL


def _number(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _marker(defs, marker_id: str, *, axis: bool = False) -> None:
    marker = _element(
        defs,
        "marker",
        id=marker_id,
        viewBox="0 0 9 9",
        refX="9",
        refY="4.5",
        markerWidth="9",
        markerHeight="9",
        markerUnits="userSpaceOnUse",
        orient="auto-start-reverse",
    )
    _element(
        marker,
        "path",
        d="M 0 0 L 9 4.5 L 0 9 z",
        class_="fig-axis" if axis else "fig-vector",
    )


def _draw_grid(root, bounds: tuple[int, int, int, int]) -> None:
    x_min, x_max, y_min, y_max = bounds
    width = (x_max - x_min) * CELL
    height = (y_max - y_min) * CELL
    for x in range(x_min, x_max + 1):
        px, _ = _coords(x, 0, bounds)
        _element(root, "line", x1=px, y1=0, x2=px, y2=height, class_="fig-grid")
    for y in range(y_min, y_max + 1):
        _, py = _coords(0, y, bounds)
        _element(root, "line", x1=0, y1=py, x2=width, y2=py, class_="fig-grid")


def _draw_axes(root, bounds: tuple[int, int, int, int], marker_id: str) -> None:
    x_min, x_max, y_min, y_max = bounds
    width = (x_max - x_min) * CELL
    height = (y_max - y_min) * CELL
    zero_x, zero_y = _coords(0, 0, bounds)
    if y_min <= 0 <= y_max:
        _element(
            root, "line", x1=0, y1=zero_y, x2=width, y2=zero_y,
            class_="fig-axis", marker_end=f"url(#{marker_id})",
        )
        label = _element(root, "text", x=width + 7, y=zero_y + 4, class_="fig-axis")
        label.text = "x"
        if x_min <= 1 <= x_max:
            one_x, _ = _coords(1, 0, bounds)
            _element(root, "line", x1=one_x, y1=zero_y - 4, x2=one_x, y2=zero_y + 4, class_="fig-axis")
            tick = _element(root, "text", x=one_x + 4, y=zero_y + 16, class_="fig-axis")
            tick.text = "1"
    if x_min <= 0 <= x_max:
        _element(
            root, "line", x1=zero_x, y1=height, x2=zero_x, y2=0,
            class_="fig-axis", marker_end=f"url(#{marker_id})",
        )
        label = _element(root, "text", x=zero_x + 9, y=-5, class_="fig-axis")
        label.text = "y"
        if y_min <= 1 <= y_max:
            _, one_y = _coords(0, 1, bounds)
            _element(root, "line", x1=zero_x - 4, y1=one_y, x2=zero_x + 4, y2=one_y, class_="fig-axis")
            tick = _element(
                root,
                "text",
                x=zero_x - 7,
                y=one_y - 6,
                class_="fig-axis",
                text_anchor="end",
            )
            tick.text = "1"
    if x_min <= 0 <= x_max and y_min <= 0 <= y_max:
        origin = _element(
            root,
            "text",
            x=zero_x - 7,
            y=zero_y + 16,
            class_="fig-axis",
            text_anchor="end",
        )
        origin.text = "0"


def _draw_point(root, name: str, point: list[float], bounds, *, function_spec=None) -> None:
    px, py = _coords(point[0], point[1], bounds)
    x_min, x_max, y_min, y_max = bounds
    width = (x_max - x_min) * CELL
    height = (y_max - y_min) * CELL
    zero_x, zero_y = _coords(0, 0, bounds)
    _element(root, "circle", cx=_number(px), cy=_number(py), r=3.5, class_="fig-point")

    # Choose the quadrant with more room, then force labels away from axes.
    place_right = width - px >= px
    place_below = height - py >= py
    if function_spec is not None:
        direction = 1 if place_right else -1
        nearby_y = _function_value(function_spec, point[0] + direction * 0.05)
        if nearby_y is not None and math.isfinite(nearby_y):
            # If the curve continues above the point, put the label below,
            # and vice versa, so the label does not follow the tangent.
            place_below = nearby_y > point[1]
    if x_min <= 0 <= x_max and abs(px - zero_x) < 14:
        place_right = width - px >= px
    if y_min <= 0 <= y_max and abs(py - zero_y) < 14:
        place_below = height - py >= py
    label_x = px + 9 if place_right else px - 9
    label_y = py + 16 if place_below else py - 9
    if y_min <= 0 <= y_max and abs(label_y - zero_y) < 12:
        place_below = py >= zero_y
        label_y = py + 16 if place_below else py - 9
    label = _element(
        root,
        "text",
        x=_number(label_x),
        y=_number(label_y),
        class_="fig-label",
        text_anchor="start" if place_right else "end",
    )
    label.text = name


def _grid_layout(spec: dict) -> tuple[dict[str, list[float]], tuple[int, int, int, int]]:
    if "vectors" not in spec:
        points = spec.get("points", {})
        xs = [point[0] for point in points.values()]
        ys = [point[1] for point in points.values()]
        return points, (*_bounded_range(xs), *_bounded_range(ys))

    placed: dict[str, list[float]] = {}
    all_x: list[float] = []
    all_y: list[float] = []
    for index, (name, (dx, dy)) in enumerate(spec["vectors"].items()):
        start_x = index * 2 + max(0, -dx)
        start_y = (index % 3) * 2 + max(0, -dy)
        placed[name] = [start_x, start_y, start_x + dx, start_y + dy]
        all_x.extend((start_x, start_x + dx))
        all_y.extend((start_y, start_y + dy))
    x_range = _bounded_range(all_x, include_origin=False)
    y_range = _bounded_range(all_y, include_origin=False)
    return placed, (*x_range, *y_range)


def _render_grid(root, spec: dict, bounds, vector_marker: str) -> None:
    if "vectors" in spec:
        placed, _ = _grid_layout(spec)
        for name, (x1, y1, x2, y2) in placed.items():
            px1, py1 = _coords(x1, y1, bounds)
            px2, py2 = _coords(x2, y2, bounds)
            _element(
                root, "line", x1=_number(px1), y1=_number(py1), x2=_number(px2), y2=_number(py2),
                class_="fig-vector", marker_end=f"url(#{vector_marker})",
            )
            label = _element(
                root, "text", x=_number((px1 + px2) / 2 + 5),
                y=_number((py1 + py2) / 2 - 6), class_="fig-label",
            )
            label.text = name
        return

    points = spec.get("points", {})
    for start_name, end_name in spec.get("arrows", []):
        start = points[start_name]
        end = points[end_name]
        x1, y1 = _coords(start[0], start[1], bounds)
        x2, y2 = _coords(end[0], end[1], bounds)
        _element(
            root, "line", x1=_number(x1), y1=_number(y1), x2=_number(x2), y2=_number(y2),
            class_="fig-vector", marker_end=f"url(#{vector_marker})",
        )
    for name, point in points.items():
        _draw_point(root, name, point, bounds)


def _function_value(spec: dict, x: float) -> float | None:
    kind = spec["kind"]
    try:
        if kind == "linear":
            return spec["k"] * x + spec["b"]
        if kind == "quadratic":
            return spec["a"] * x * x + spec["b"] * x + spec["c"]
        if kind == "hyperbola":
            return spec["k"] / (x + spec["shift"]) + spec["c"]
        if kind == "sqrt":
            if x + spec["shift"] < 0:
                return None
            return spec["a"] * math.sqrt(x + spec["shift"]) + spec["c"]
        if kind == "exp":
            return spec["base"] ** (x + spec["shift"]) + spec["c"]
        if x + spec["shift"] <= 0:
            return None
        return math.log(x + spec["shift"], spec["base"]) + spec["c"]
    except (OverflowError, ValueError, ZeroDivisionError):
        return None


def _function_bounds(spec: dict) -> tuple[int, int, int, int]:
    points = list(spec["points"].values())
    xs = [point[0] for point in points]
    if spec["kind"] in {"hyperbola", "sqrt", "log"}:
        boundary = -spec["shift"]
        xs.append(boundary)
        if spec["kind"] == "hyperbola":
            xs.extend((boundary - 3, boundary + 3))
    x_min, x_max = _bounded_range(xs)
    sampled_y = [point[1] for point in points]
    if "c" in spec:
        sampled_y.append(spec["c"])
    for index in range(129):
        x = x_min + (x_max - x_min) * index / 128
        y = _function_value(spec, x)
        if y is not None and math.isfinite(y) and abs(y) <= 50:
            sampled_y.append(y)
    y_min, y_max = _bounded_range(sampled_y)
    return x_min, x_max, y_min, y_max


def _draw_function(root, spec: dict, bounds) -> None:
    x_min, x_max, y_min, y_max = bounds
    segments: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    samples = max(240, (x_max - x_min) * 60)
    singularity = -spec["shift"] if spec["kind"] == "hyperbola" else None
    previous_x = None
    for index in range(samples + 1):
        x = x_min + (x_max - x_min) * index / samples
        y = _function_value(spec, x)
        crosses_singularity = (
            singularity is not None
            and previous_x is not None
            and previous_x < singularity <= x
        )
        if crosses_singularity or y is None or not math.isfinite(y) or not (y_min <= y <= y_max):
            if len(current) >= 2:
                segments.append(current)
            current = []
        if y is not None and math.isfinite(y) and y_min <= y <= y_max and not (
            singularity is not None and math.isclose(x, singularity, abs_tol=1e-10)
        ):
            current.append((x, y))
        previous_x = x
    if len(current) >= 2:
        segments.append(current)

    for segment in segments:
        commands = []
        for index, (x, y) in enumerate(segment):
            px, py = _coords(x, y, bounds)
            commands.append(f"{'M' if index == 0 else 'L'} {_number(px)} {_number(py)}")
        _element(root, "path", d=" ".join(commands), class_="fig-curve", fill="none")

    if spec.get("asymptotes"):
        if spec["kind"] == "hyperbola":
            px, _ = _coords(-spec["shift"], 0, bounds)
            _element(root, "line", x1=_number(px), y1=0, x2=_number(px), y2=(y_max - y_min) * CELL, class_="fig-asymptote")
        if spec["kind"] in {"hyperbola", "exp"}:
            _, py = _coords(0, spec["c"], bounds)
            _element(root, "line", x1=0, y1=_number(py), x2=(x_max - x_min) * CELL, y2=_number(py), class_="fig-asymptote")

    for name, point in spec["points"].items():
        _draw_point(root, name, point, bounds, function_spec=spec)


def render_figure(spec: dict) -> str:
    """Render one validated figure spec as inert, self-contained inline SVG."""
    if not spec:
        return ""
    suffix = uuid4().hex
    vector_marker = f"fig-vector-arrow-{suffix}"
    axis_marker = f"fig-axis-arrow-{suffix}"
    if spec["type"] == "grid":
        _layout, bounds = _grid_layout(spec)
        description = "Координатная сетка с точками и векторами"
        draw_axes = "vectors" not in spec
    else:
        bounds = _function_bounds(spec)
        description = "График функции с отмеченными точками"
        draw_axes = True
    x_min, x_max, y_min, y_max = bounds
    width = (x_max - x_min) * CELL
    height = (y_max - y_min) * CELL
    root = ET.Element(
        _tag("svg"),
        {
            "class": "fig-svg",
            "viewBox": (
                f"{-MARGIN} {-MARGIN} "
                f"{width + 2 * MARGIN} {height + 2 * MARGIN}"
            ),
            "width": "100%",
            "role": "img",
            "aria-label": description,
        },
    )
    title = _element(root, "title")
    title.text = description
    defs = _element(root, "defs")
    _marker(defs, vector_marker)
    _marker(defs, axis_marker, axis=True)
    _draw_grid(root, bounds)
    if draw_axes:
        _draw_axes(root, bounds, axis_marker)
    if spec["type"] == "grid":
        _render_grid(root, spec, bounds, vector_marker)
    else:
        _draw_function(root, spec, bounds)
    return ET.tostring(root, encoding="unicode", short_empty_elements=True)
