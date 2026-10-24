"""Apply versioned in-code markup to the knowledge graph safely."""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db import transaction

from .models import KnowledgeDependency, KnowledgeNode, TopicCluster
from .time_estimates import SKILL_MINUTES


MANAGED_FIELDS = (
    "title", "cluster", "node_type", "skill_class", "layer",
    "assessment_mode", "group_aggregation", "exam_part", "ege_task_numbers",
    "is_cross_domain", "is_embedded", "hours_estimate", "order",
)
LEGACY_CLUSTER_TITLES = (
    "Тригонометрия (задание 14)",
    "Тригонометрия (задание 13)",
)


@dataclass
class LoadReport:
    """Changes made while applying one markup set."""

    markup: str = ""
    version: str = ""
    clusters_created: list[str] = field(default_factory=list)
    clusters_updated: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    changes: list[str] = field(default_factory=list)
    hours_changed: int = 0
    edges_created: int = 0
    edges_updated: int = 0
    edges_removed: int = 0
    orphans: list[str] = field(default_factory=list)
    blocked_orphans: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    legacy_clusters_removed: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(
            self.clusters_created or self.clusters_updated or self.created
            or self.updated or self.removed or self.edges_created
            or self.edges_updated or self.edges_removed
            or self.legacy_clusters_removed
        )

    def lines(self) -> list[str]:
        out = [f"Разметка «{self.markup}» ({self.version})"]
        out.append(
            f"  разделы: создано {len(self.clusters_created)}, "
            f"обновлено {len(self.clusters_updated)}"
        )
        out.append(
            f"  узлы: создано {len(self.created)}, "
            f"обновлено {len(self.updated)}, без изменений {self.unchanged}"
        )
        out.extend(f"    {line}" for line in self.changes)
        out.append(f"  оценка часов: изменено {self.hours_changed}")
        out.append(
            f"  связи: создано {self.edges_created}, "
            f"обновлено {self.edges_updated}, удалено {self.edges_removed}"
        )
        if self.orphans:
            out.append("  лишние узлы (в книге их больше нет): " + ", ".join(self.orphans))
        if self.blocked_orphans:
            out.append(
                "  не удалить — есть задачи или история учеников: "
                + ", ".join(self.blocked_orphans)
            )
        if self.removed:
            out.append("  удалено: " + ", ".join(self.removed))
        if self.legacy_clusters_removed:
            out.append(
                "  удалены устаревшие разделы: "
                + ", ".join(f"«{title}»" for title in self.legacy_clusters_removed)
            )
        return out


def _task_numbers(skill: dict, *, is_group: bool) -> list[int]:
    numbers = [] if is_group else skill.get("ege_task_numbers", [])
    if not isinstance(numbers, list):
        raise ValueError(
            f"{skill['code']}.ege_task_numbers: ожидался список целых чисел от 1 до 20"
        )
    invalid = [
        number for number in numbers
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= 20
    ]
    if invalid:
        raise ValueError(
            f"{skill['code']}.ege_task_numbers: недопустимые номера {invalid!r}; "
            "ожидались целые числа от 1 до 20"
        )
    return sorted(set(numbers))


def _target_values(skill: dict, cluster: TopicCluster, order: int, hours_by_code: dict) -> dict:
    """Return the node fields owned by the current markup."""
    is_group = skill.get("node_type") == KnowledgeNode.NodeType.GROUP
    skill_class = skill.get("skill_class", KnowledgeNode.SkillClass.PROCEDURAL)
    return {
        "title": skill["title"],
        "cluster": cluster,
        "node_type": skill.get("node_type", KnowledgeNode.NodeType.ATOMIC),
        "skill_class": skill_class,
        "layer": (
            KnowledgeNode.Layer.EXAM_READINESS
            if skill_class in (KnowledgeNode.SkillClass.FORMATTING, "exam_readiness")
            else KnowledgeNode.Layer.SUBJECT
        ),
        "assessment_mode": (
            KnowledgeNode.AssessmentMode.RUBRIC
            if skill_class == KnowledgeNode.SkillClass.PROOF
            else KnowledgeNode.AssessmentMode.DETERMINISTIC
        ),
        "group_aggregation": KnowledgeNode.GroupAggregation.AVERAGE,
        "exam_part": skill["exam_part"],
        "ege_task_numbers": _task_numbers(skill, is_group=is_group),
        "is_cross_domain": bool(skill.get("cross_domain")),
        "is_embedded": bool(skill.get("embedded")),
        "hours_estimate": (
            0
            if is_group or skill.get("embedded")
            else hours_by_code.get(skill["code"], 0)
        ),
        "order": order,
    }


def _diff(node: KnowledgeNode, target: dict) -> list[str]:
    changes = []
    for name in MANAGED_FIELDS:
        current, wanted = getattr(node, name), target[name]
        if current != wanted:
            shown_current = current.title if name == "cluster" else current
            shown_wanted = wanted.title if name == "cluster" else wanted
            changes.append(f"{node.code}.{name}: {shown_current!r} → {shown_wanted!r}")
    return changes


def load_markup(
    name: str, *, dry_run: bool = False, prune: bool = False
) -> LoadReport:
    """Apply markup idempotently, matching nodes globally by stable code."""
    from .markup import MARKUP_ALIASES, MARKUP_SETS

    canonical_name = MARKUP_ALIASES.get(name, name)
    markup = MARKUP_SETS[canonical_name]
    report = LoadReport(markup=canonical_name, version=getattr(markup, "VERSION", ""))
    wanted_codes = {skill["code"] for skill in markup.SKILLS}
    hours_by_code = {
        code: round(minutes / 60, 3) for code, minutes in SKILL_MINUTES.items()
    }

    with transaction.atomic():
        clusters = _load_clusters(markup, report)
        existing = {
            node.code: node
            for node in KnowledgeNode.objects.filter(code__in=wanted_codes).select_related("cluster")
        }

        for order, skill in enumerate(markup.SKILLS):
            target = _target_values(skill, clusters[skill["cluster"]], order, hours_by_code)
            node = existing.get(skill["code"])
            if node is None:
                node = KnowledgeNode(code=skill["code"], **target)
                node.save()
                existing[skill["code"]] = node
                report.created.append(skill["code"])
                if target["hours_estimate"] != 0:
                    report.hours_changed += 1
                continue
            changes = _diff(node, target)
            if not changes:
                report.unchanged += 1
                continue
            if node.hours_estimate != target["hours_estimate"]:
                report.hours_changed += 1
            report.updated.append(skill["code"])
            report.changes.extend(changes)
            for field_name, value in target.items():
                setattr(node, field_name, value)
            node.save(update_fields=list(target))

        for skill in markup.SKILLS:
            node = existing[skill["code"]]
            parent_code = skill.get("parent") or None
            parent = existing.get(parent_code) if parent_code else None
            if node.parent_id == (parent.pk if parent else None):
                continue
            old_parent = node.parent.code if node.parent_id else "—"
            report.changes.append(f"{node.code}.parent: {old_parent} → {parent_code or '—'}")
            if node.code not in report.created and node.code not in report.updated:
                report.updated.append(node.code)
                report.unchanged = max(0, report.unchanged - 1)
            node.parent = parent
            node.save(update_fields=["parent"])

        _load_edges(markup, existing, report)
        _handle_orphans(set(clusters.values()), wanted_codes, report, prune=prune)
        _remove_empty_legacy_clusters(report)
        if dry_run:
            transaction.set_rollback(True)
    return report


def _load_clusters(markup, report: LoadReport) -> dict[str, TopicCluster]:
    clusters = {}
    for data in markup.CLUSTERS:
        cluster = TopicCluster.objects.filter(title=data["title"]).first()
        if cluster is None:
            cluster = TopicCluster.objects.create(
                title=data["title"], order=data["order"], color=data["color"],
                exam_weight=data.get("exam_weight", 1.0),
            )
            report.clusters_created.append(data["title"])
        else:
            fields = []
            for field_name in ("order", "color"):
                if getattr(cluster, field_name) != data[field_name]:
                    report.changes.append(
                        f"раздел {data['title']}.{field_name}: "
                        f"{getattr(cluster, field_name)!r} → {data[field_name]!r}"
                    )
                    setattr(cluster, field_name, data[field_name])
                    fields.append(field_name)
            if fields:
                cluster.save(update_fields=fields)
                report.clusters_updated.append(data["title"])
        clusters[data["title"]] = cluster
    return clusters


def _load_edges(markup, nodes: dict[str, KnowledgeNode], report: LoadReport) -> None:
    node_ids = [node.pk for node in nodes.values()]
    existing = {
        (dependency.node_id, dependency.prerequisite_id): dependency
        for dependency in KnowledgeDependency.objects.filter(
            node_id__in=node_ids, prerequisite_id__in=node_ids
        )
    }
    wanted = set()
    for edge in markup.EDGES:
        kind = edge.get("kind", KnowledgeDependency.Kind.PREREQUISITE)
        if kind not in KnowledgeDependency.Kind.values:
            raise ValueError(
                f"Неизвестный вид связи {kind!r}: "
                f"{edge.get('prerequisite', '?')} → {edge.get('node', '?')}"
            )
        node, prerequisite = nodes.get(edge["node"]), nodes.get(edge["prerequisite"])
        if node is None or prerequisite is None:
            raise ValueError(
                f"Связь ссылается на неизвестный навык: "
                f"{edge['prerequisite']} → {edge['node']}"
            )
        key = (node.pk, prerequisite.pk)
        wanted.add(key)
        dependency = existing.get(key)
        if dependency is None:
            report.edges_created += 1
            KnowledgeDependency.objects.create(node=node, prerequisite=prerequisite, kind=kind)
        elif dependency.kind != kind:
            report.edges_updated += 1
            report.changes.append(
                f"{prerequisite.code} → {node.code}: {dependency.kind} → {kind}"
            )
            dependency.kind = kind
            dependency.save(update_fields=["kind"])

    for key, dependency in existing.items():
        if key not in wanted:
            report.edges_removed += 1
            dependency.delete()


def _handle_orphans(
    clusters: set[TopicCluster], wanted: set[str], report: LoadReport, *, prune: bool
) -> None:
    from apps.content.models import AssignmentSkillTag

    nodes = KnowledgeNode.objects.filter(cluster__in=clusters).exclude(code__in=wanted)
    for node in nodes.order_by("code"):
        report.orphans.append(node.code)
        held_by_tasks = AssignmentSkillTag.objects.filter(node=node).exists()
        held_by_students = node.masteries.exists() or node.children.exists()
        if held_by_tasks or held_by_students:
            report.blocked_orphans.append(node.code)
        elif prune:
            report.removed.append(node.code)
            node.delete()


def _remove_empty_legacy_clusters(report: LoadReport) -> None:
    for cluster in TopicCluster.objects.filter(title__in=LEGACY_CLUSTER_TITLES):
        if not cluster.nodes.exists():
            report.legacy_clusters_removed.append(cluster.title)
            cluster.delete()
