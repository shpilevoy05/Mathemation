from __future__ import annotations

from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import ParentProfile, StudentProfile
from apps.content.models import Assignment, DailyChallenge
from apps.planning.models import StudyPlanItem
from apps.planning.services import get_active_plan


DEMO_ROUTES = {
    "/": "/demo/",
    "/map/": "/demo/map/",
    "/track/": "/demo/track/",
    "/forecast/": "/demo/forecast/",
    "/schedule/": "/demo/schedule/",
    "/practice/backlog/": "/demo/practice/",
    "/daily/": "/demo/daily/",
    "/diagnostics/": "/demo/diagnostics/",
    "/mocks/": "/demo/mocks/",
    "/mocks/result/": "/demo/mocks/result/",
    "/arena/": "/demo/arena/",
    "/leagues/": "/demo/leagues/",
    "/shop/": "/demo/shop/",
    "/parent/": "/demo/parent/",
}


def showcase_student():
    return (
        StudentProfile.objects.filter(is_showcase=True)
        .select_related("user")
        .order_by("pk")
        .first()
    )


def showcase_parent():
    return (
        ParentProfile.objects.filter(is_showcase=True)
        .select_related("user")
        .prefetch_related("children__user")
        .order_by("pk")
        .first()
    )


def allowed_assignment_ids(student) -> set[int]:
    if student is None:
        return set()
    ids = set(curated_try_tasks(student).values_list("pk", flat=True))
    challenge = DailyChallenge.objects.filter(
        date=timezone.localdate(), is_active=True
    ).first()
    if challenge:
        ids.add(challenge.assignment_id)
    plan = get_active_plan(student)
    if plan:
        node_ids = plan.items.filter(
            due_date=timezone.localdate(), node__isnull=False
        ).values_list("node_id", flat=True)
        ids.update(
            Assignment.objects.filter(skill_tags__node_id__in=node_ids)
            .values_list("pk", flat=True)
            .distinct()
        )
    return ids


def curated_try_tasks(student):
    solved = student.attempts.values_list("assignment_id", flat=True)
    tasks = Assignment.objects.filter(
        exam_part=Assignment.Part.PART1
    ).exclude(correct_answer="").exclude(pk__in=solved).order_by("difficulty", "pk")
    if tasks.count() < 5:
        tasks = Assignment.objects.filter(
            exam_part=Assignment.Part.PART1
        ).exclude(correct_answer="").order_by("difficulty", "pk")
    return tasks[:5]


def demo_payload(role: str, student=None) -> dict:
    payload = {
        "active": True,
        "role": role,
        "signup_url": reverse("signup"),
        "routes": DEMO_ROUTES,
    }
    if role == "student" and student is not None:
        payload["account_name"] = student.user.get_full_name() or student.user.username
        payload["try_tasks"] = [
            {
                "id": task.pk,
                "number": (task.skills.first().ege_task_numbers or [None])[0]
                if task.skills.exists() else None,
                "title": task.title,
                "condition": task.statement,
                "figure_svg": task.figure_svg,
            }
            for task in curated_try_tasks(student)
        ]
    return payload
