"""Diagnostic completion → mastery map seed → study plan."""
from django.db import transaction
from django.utils import timezone

from apps.knowledge.models import KnowledgeNode
from apps.knowledge.services import set_mastery
from apps.planning.services import assign_trajectory, build_study_plan
from apps.progress.services import create_snapshot, predict_score

from .entry_set import ENTRY_DIAGNOSTIC_TITLE, TASK_REFS
from .models import DiagnosticResult, DiagnosticTest


def entry_diagnostic():
    """Return the active owner-approved entry diagnostic, if it is loaded."""
    return DiagnosticTest.objects.filter(
        title=ENTRY_DIAGNOSTIC_TITLE,
        is_active=True,
    ).first()


def diagnostic_assignments(test: DiagnosticTest):
    """Return entry assignments in owner-approved order without schema changes."""
    assignments = list(test.assignments.all())
    if test.title != ENTRY_DIAGNOSTIC_TITLE:
        return assignments
    by_ref = {assignment.source_ref: assignment for assignment in assignments}
    return [by_ref[ref] for ref in TASK_REFS if ref in by_ref]


@transaction.atomic
def save_diagnostic_test(test: DiagnosticTest, *, title, is_active, add_assignments=()):
    test.title = title
    test.is_active = is_active
    test.full_clean()
    test.save()
    if add_assignments:
        test.assignments.add(*add_assignments)
    return test


def remove_diagnostic_assignment(test: DiagnosticTest, assignment) -> None:
    test.assignments.remove(assignment)


def start_diagnostic(student, test: DiagnosticTest) -> DiagnosticResult:
    result = DiagnosticResult.objects.create(student=student, test=test)
    from apps.events.models import Event
    from apps.events.services import log_event

    log_event(
        Event.Type.DIAGNOSTIC_STARTED,
        student=student,
        test_id=test.id,
        result_id=result.id,
    )
    return result


def complete_diagnostic(result: DiagnosticResult) -> DiagnosticResult:
    """Seed the mastery map from diagnostic attempts, then build the plan.

    Seeding rule (MVP): per node, mastery = correct_share * 100 across the
    diagnostic attempts touching that node; untouched nodes stay at 0.
    """
    student = result.student
    per_node: dict[int, list[bool]] = {}
    for attempt in result.attempts.filter(is_correct__isnull=False).select_related("assignment"):
        for tag in attempt.assignment.skill_tags.all():
            per_node.setdefault(tag.node_id, []).append(attempt.is_correct)
    for node_id, answers in per_node.items():
        node = KnowledgeNode.objects.get(pk=node_id)
        set_mastery(student, node, 100.0 * sum(answers) / len(answers))

    result.primary_score = result.attempts.filter(is_correct=True).count()
    predicted, _ = predict_score(student)
    result.estimated_score = predicted
    result.status = DiagnosticResult.Status.COMPLETED
    result.completed_at = timezone.now()
    result.save()

    if student.start_score is None:
        student.start_score = predicted
        student.save(update_fields=["start_score"])

    assign_trajectory(student, student.target_score)
    build_study_plan(student)
    create_snapshot(student)
    from apps.events.models import Event
    from apps.events.services import log_event

    log_event(
        Event.Type.DIAGNOSTIC_SUBMITTED,
        student=student,
        test_id=result.test_id,
        result_id=result.id,
        primary_score=result.primary_score,
        estimated_score=result.estimated_score,
    )
    return result
