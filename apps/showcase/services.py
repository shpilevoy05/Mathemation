from __future__ import annotations

from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.http import HttpResponse
from django.shortcuts import render
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_cache_control

from apps.accounts.models import ParentProfile, StudentProfile
from apps.billing.services import demo_price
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

SHOWCASE_DEMO_PATHS = tuple(DEMO_ROUTES.values())
SHOWCASE_WARM_PATHS = ("/", *SHOWCASE_DEMO_PATHS)
SHOWCASE_CACHE_VERSION_KEY = "showcase:page-version"
SHOWCASE_CACHE_PREFIX = "showcase:page"
SHOWCASE_BROWSER_MAX_AGE = 600


def showcase_cache_version() -> str:
    version = cache.get(SHOWCASE_CACHE_VERSION_KEY)
    if version is None:
        candidate = uuid4().hex
        cache.add(SHOWCASE_CACHE_VERSION_KEY, candidate, timeout=None)
        version = cache.get(SHOWCASE_CACHE_VERSION_KEY) or candidate
    return str(version)


def showcase_page_cache_key(path: str, version: str | None = None) -> str:
    daily = f":{timezone.localdate().isoformat()}" if path == "/" else ""
    return f"{SHOWCASE_CACHE_PREFIX}:{version or showcase_cache_version()}{daily}:{path}"


def bump_showcase_cache_version() -> str:
    old_version = cache.get(SHOWCASE_CACHE_VERSION_KEY)
    version = uuid4().hex
    cache.set(SHOWCASE_CACHE_VERSION_KEY, version, timeout=None)
    if old_version is not None:
        cache.delete_many(
            showcase_page_cache_key(path, str(old_version))
            for path in SHOWCASE_WARM_PATHS
        )
    return version


def shared_render_request(request, *, demo=None, chrome_student=None):
    """Build a cookie- and account-independent request for shared HTML."""
    shared_request = RequestFactory().get(request.path)
    shared_request.user = AnonymousUser()
    shared_request.resolver_match = request.resolver_match
    if demo is not None:
        shared_request.demo = demo
    if chrome_student is not None:
        shared_request.chrome_student = chrome_student
    return shared_request


def cached_showcase_render(
    request,
    template_name: str,
    context: dict,
    *,
    demo=None,
    chrome_student=None,
):
    """Cache only shared HTML bytes; response cookies are always per request."""
    if demo is not None:
        request._showcase_shared_html = True
    key = showcase_page_cache_key(request.path)
    body = cache.get(key)
    if body is None:
        shared_request = shared_render_request(
            request, demo=demo, chrome_student=chrome_student
        )
        response = render(shared_request, template_name, context)
        if response.status_code == 200:
            cache.set(key, response.content, timeout=None)
    else:
        response = HttpResponse(body, content_type="text/html; charset=utf-8")
    patch_cache_control(
        response, private=True, max_age=SHOWCASE_BROWSER_MAX_AGE
    )
    return response


def _showcase_warm_client_options() -> dict:
    public_site_url = settings.PUBLIC_SITE_URL
    if public_site_url:
        parsed_url = urlsplit(public_site_url)
        host = parsed_url.netloc
        secure = parsed_url.scheme.lower() == "https"
    else:
        host = next(
            (
                allowed_host.lstrip(".")
                for allowed_host in settings.ALLOWED_HOSTS
                if allowed_host != "*" and allowed_host.lstrip(".")
            ),
            "localhost",
        )
        secure = False
    return {"HTTP_HOST": host or "localhost", "secure": secure}


def warm_showcase_cache() -> tuple[int, float]:
    from django.test import Client

    started = perf_counter()
    client = Client()
    request_options = _showcase_warm_client_options()
    for path in SHOWCASE_WARM_PATHS:
        response = client.get(path, **request_options)
        if response.status_code != 200:
            raise RuntimeError(
                f"Cannot warm showcase cache for {path}: HTTP {response.status_code}."
            )
        if cache.get(showcase_page_cache_key(path)) is None:
            raise RuntimeError(f"Showcase page was not cached after warming: {path}.")
    return len(SHOWCASE_WARM_PATHS), perf_counter() - started


def rebuild_showcase_cache() -> tuple[str, int, float]:
    version = bump_showcase_cache_version()
    page_count, elapsed = warm_showcase_cache()
    return version, page_count, elapsed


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
        "price": demo_price(),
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
