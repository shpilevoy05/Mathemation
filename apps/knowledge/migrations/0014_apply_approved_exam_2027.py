# Data-irreversible: old labels and profile links were not snapshotted.
"""Apply the approved 2027 numbering while retaining learning history."""

from django.db import migrations
from django.db.models import Count, Q, Sum

from apps.content.approved_wbs import approved_items
from apps.exams.format_2027 import MAX_PRIMARY_SCORE, PRIMARY_TO_SCALED, TASKS, YEAR
from apps.knowledge.approved_numbering_2027 import approved_skill_numbers
from apps.knowledge.markup.ege2027 import SKILLS


def forward(apps, schema_editor):
    using = schema_editor.connection.alias
    profile_model = apps.get_model("exams", "ExamProfile")
    profile = profile_model.objects.using(using).filter(year=YEAR, max_primary_score=33).first()
    if profile is None:
        return

    node_model = apps.get_model("knowledge", "KnowledgeNode")
    task_model = apps.get_model("exams", "ExamTask")
    link_model = apps.get_model("exams", "ExamTaskSkill")
    assignment_model = apps.get_model("content", "Assignment")
    nodes = node_model.objects.using(using)
    tasks = task_model.objects.using(using)
    links = link_model.objects.using(using)
    numbers_by_code = {skill["code"]: skill["ege_task_numbers"] for skill in SKILLS}
    ids_by_number = {}
    for node in nodes.only("pk", "code", "ege_task_numbers").iterator():
        numbers = numbers_by_code.get(node.code)
        if numbers is None:
            numbers = approved_skill_numbers(node.code, node.ege_task_numbers)
        if numbers != node.ege_task_numbers:
            nodes.filter(pk=node.pk).update(ege_task_numbers=numbers)
        for number in numbers:
            ids_by_number.setdefault(number, []).append(node.pk)

    assignments = assignment_model.objects.using(using)
    bank = {item["wbs_id"]: item for item in approved_items()}
    difficulty_by_number = {number: difficulty for number, _, _, difficulty, _ in TASKS}
    for assignment in assignments.filter(source_ref__in=bank).only("pk", "source_ref", "title").iterator():
        item = bank[assignment.source_ref]
        number = item["ege_task"]
        _, separator, title = assignment.title.partition(". ")
        new_title = f"№{number}. {title}" if separator else f"№{number}"
        if not assignment.title.startswith("№"):
            new_title = assignment.title
        assignments.filter(pk=assignment.pk).update(
            title=new_title, difficulty=difficulty_by_number[number],
        )

    # Archive invalid variants so they cannot produce a new miscalibrated result.
    # Attempts can still be opened and completed using their result IDs.
    mock_model = apps.get_model("mocks", "MockExam")
    active_mocks = mock_model.objects.using(using).filter(is_active=True, is_showcase=False)
    variants = active_mocks.annotate(
        part1_count=Count("assignments", filter=Q(assignments__exam_part=1)),
        part2_count=Count("assignments", filter=Q(assignments__exam_part=2)),
        total_score=Sum("assignments__max_score"),
    )
    incompatible = variants.filter(kind="full").exclude(
        part1_count=12, part2_count=7, total_score=MAX_PRIMARY_SCORE,
    ).values_list("pk", flat=True)
    active_mocks.filter(pk__in=list(incompatible)).update(is_active=False)

    for number, part, score, difficulty, title in TASKS:
        task, _ = tasks.update_or_create(
            profile_id=profile.pk, number=number,
            defaults={"exam_part": part, "max_score": score, "difficulty": difficulty, "title": title},
        )
        existing = links.filter(task_id=task.pk)
        wanted = set(ids_by_number.get(number, ()))
        if wanted:
            existing.exclude(node_id__in=wanted).delete()
        else:
            existing.delete()
        for node_id in wanted - set(existing.values_list("node_id", flat=True)):
            links.create(task_id=task.pk, node_id=node_id)
    tasks.filter(profile_id=profile.pk, number=20).delete()
    profile_model.objects.using(using).filter(pk=profile.pk).update(
        max_primary_score=MAX_PRIMARY_SCORE,
        primary_to_scaled=list(PRIMARY_TO_SCALED),
        scale_is_official=False,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("knowledge", "0013_knowledgenode_is_embedded"),
        ("content", "0014_assignment_figure"),
        ("mocks", "0005_mockexam_is_showcase"),
    ]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
