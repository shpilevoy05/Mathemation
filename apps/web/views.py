"""Server-rendered student cabinet views."""

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.templatetags.static import static

from apps.billing.access import Feature
from apps.billing.gate import require_feature
from apps.exams.services import exam_countdown

from apps.marketing.models import Landing
from apps.marketing.services import capture_landing_touch
from apps.practice.models import Attempt
from apps.showcase.demo_lessons import DEMO_LESSONS
from apps.showcase.services import cached_showcase_render

from . import services
from .permissions import is_expert, is_methodist, is_smm
from .seo import public_url


def _render_student_page(request, template_name, context_factory, *args, **kwargs):
    student = getattr(request.user, "student_profile", None)
    context = {"student": student}
    if student is not None:
        context.update(context_factory(student, *args, **kwargs))
    return render(request, template_name, context)


def _landing_context(request) -> dict:
    return {
        "demo_urls": {"student": "/demo/", "parent": "/demo/parent/"},
        "signup_url": reverse("signup"),
        "login_url": reverse("login"),
        "pricing_url": reverse("pricing"),
        "telegram_url": "https://t.me/matemationege",
        "canonical_url": public_url(request, "/"),
        "og_image_url": public_url(request, static("img/og-landing.png")),
        "exam_countdown": exam_countdown(),
    }


LANDING_VARIANTS = ("a", "b", "c")


def landing_variant(request, slug):
    """Посадочные варианты A/B/C для рекламных кампаний (docs/marketing-ab.md).

    Открыты всем: на них ведёт реклама в Директе. Закрыты от индексации, чтобы
    не спорить с главной в поиске. HTML общий для всех гостей и кешируется, как
    главная; источник посетителя пишется в cookie ответа, а не в HTML.
    """
    if slug not in LANDING_VARIANTS:
        raise Http404
    context = _landing_context(request)
    context.update({
        "variant": slug,
        "variants": LANDING_VARIANTS,
        "lessons": DEMO_LESSONS,
        "landing_variant": slug,
        # Переключатель вариантов — инструмент сравнения при разработке.
        "show_variant_switch": settings.DEBUG,
    })
    response = cached_showcase_render(request, f"landing_variants/{slug}.html", context)
    capture_landing_touch(request, response, slug)
    return response


def dashboard(request):
    if not request.user.is_authenticated:
        context = _landing_context(request)
        context["landing_variant"] = Landing.MAIN
        response = cached_showcase_render(request, "landing.html", context)
        capture_landing_touch(request, response, Landing.MAIN)
        return response
    if is_smm(request.user) and not (
        is_methodist(request.user) or is_expert(request.user)
    ):
        return redirect("admin:social_agent_post_changelist")
    return _render_student_page(request, "dashboard.html", services.dashboard_context)


@login_required
def knowledge_map(request):
    return _render_student_page(
        request,
        "knowledge_map.html",
        services.knowledge_map_context,
        overlay=request.GET.get("overlay") == "ceiling",
    )


@login_required
@require_feature(Feature.LESSONS)
def knowledge_node(request, node_id):
    return _render_student_page(
        request, "knowledge_node.html", services.knowledge_node_context, node_id=node_id
    )


@login_required
def track(request):
    return _render_student_page(request, "track.html", services.track_context)


@login_required
@require_feature(Feature.LESSONS)
def lesson(request, node_id):
    context = request.GET.get("context", Attempt.Context.LESSON)
    return _render_student_page(
        request,
        "lesson.html",
        services.lesson_context,
        node_id=node_id,
        attempt_context=context,
    )


@login_required
def shop(request):
    return _render_student_page(request, "shop.html", services.shop_context)


@login_required
def schedule(request):
    """Календарь занятий. Не гейтим: видеть план — не то же, что заниматься."""
    return _render_student_page(
        request, "schedule.html", services.schedule_context,
        year=request.GET.get("year"), month=request.GET.get("month"),
    )


@login_required
def arena(request):
    """Арена: друзья, вызовы и партии."""
    return _render_student_page(request, "arena.html", services.arena_context)


@login_required
def leagues(request):
    """Лига: своя когорта и таблица месяца. Не гейтим: соревнование —
    не платная функция, а способ вернуть ученика к занятиям."""
    return _render_student_page(request, "leagues.html", services.leagues_context)


@login_required
def arena_match(request, match_id):
    return _render_student_page(
        request, "arena_match.html", services.arena_match_context, match_id=match_id
    )


@login_required
@require_feature(Feature.LESSONS)
def homework(request):
    return _render_student_page(request, "homework.html", services.homework_context)


@login_required
def daily_challenge(request):
    return _render_student_page(
        request, "daily_challenge.html", services.daily_challenge_context
    )


@login_required
def diagnostics(request):
    return _render_student_page(request, "diagnostics.html", services.diagnostics_context)


@login_required
def diagnostic_run(request, result_id):
    return _render_student_page(
        request, "diagnostic_run.html", services.diagnostic_run_context, result_id=result_id
    )


@login_required
@require_feature(Feature.PRACTICE)
def practice_backlog(request):
    return _render_student_page(
        request, "practice_backlog.html", services.practice_backlog_context
    )


@login_required
def forecast(request):
    return _render_student_page(request, "forecast.html", services.forecast_context)


@login_required
@require_feature(Feature.MOCKS)
def mocks(request):
    return _render_student_page(request, "mocks.html", services.mocks_context)


@login_required
@require_feature(Feature.MOCKS)
def mock_run(request, result_id):
    return _render_student_page(
        request, "mock_run.html", services.mock_run_context, result_id=result_id
    )


@login_required
@require_feature(Feature.MOCKS)
def mock_result(request, result_id):
    return _render_student_page(
        request, "mock_result.html", services.mock_result_context, result_id=result_id
    )


@login_required
def parent_dashboard(request):
    from apps.accounts.forms import ParentInviteAcceptanceForm

    parent = getattr(request.user, "parent_profile", None)
    context = {"parent": parent}
    if parent is not None:
        context.update(services.parent_context(parent))
        if context.get("child") is None:
            context["parent_link_form"] = ParentInviteAcceptanceForm()
    return render(request, "parent_dashboard.html", context)


@login_required
def expert_queue(request):
    allowed = is_expert(request.user) or is_methodist(request.user)
    if is_smm(request.user) and not allowed:
        raise PermissionDenied
    context = {"allowed": allowed}
    if allowed:
        context.update(services.expert_queue_context(request.user))
    return render(request, "expert/queue.html", context)


@login_required
def expert_review(request, review_id):
    allowed = is_expert(request.user) or is_methodist(request.user)
    if is_smm(request.user) and not allowed:
        raise PermissionDenied
    context = {"allowed": allowed}
    if allowed:
        context.update(services.expert_review_context(request.user, review_id))
    return render(request, "expert/review.html", context)


@login_required
def methodist_dashboard(request):
    allowed = is_methodist(request.user)
    if is_smm(request.user) and not allowed:
        raise PermissionDenied
    context = {"allowed": allowed}
    if allowed:
        context.update(services.methodist_context())
    return render(request, "methodist/dashboard.html", context)
