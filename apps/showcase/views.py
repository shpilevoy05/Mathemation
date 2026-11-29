from types import SimpleNamespace

from django.http import HttpResponseNotAllowed
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.http import require_GET
from rest_framework import serializers, status, views
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apps.content.models import Assignment
from apps.mocks.models import MockExamResult
from apps.web import services as web_services

from .services import (
    allowed_assignment_ids,
    cached_showcase_render,
    curated_try_tasks,
    demo_payload,
    showcase_parent,
    showcase_student,
)


PAGE_CONFIG = {
    "dashboard": ("dashboard.html", web_services.dashboard_context),
    "map": ("knowledge_map.html", web_services.knowledge_map_context),
    "track": ("track.html", web_services.track_context),
    "forecast": ("forecast.html", web_services.forecast_context),
    "schedule": ("schedule.html", web_services.schedule_context),
    "practice": ("practice_backlog.html", web_services.practice_backlog_context),
    "daily": ("daily_challenge.html", web_services.daily_challenge_context),
    "diagnostics": ("diagnostics.html", web_services.diagnostics_context),
    "mocks": ("mocks.html", web_services.mocks_context),
    "arena": ("arena.html", web_services.arena_context),
    "leagues": ("leagues.html", web_services.leagues_context),
    "shop": ("shop.html", web_services.shop_context),
}


@ensure_csrf_cookie
@require_GET
def demo_page(request, page):
    student = showcase_student()
    demo = demo_payload("student", student)
    context = {"student": student, "demo": demo, "demo_preparing": student is None}
    if student is not None:
        template_name, factory = PAGE_CONFIG[page]
        if page in {"dashboard", "map", "daily", "shop"}:
            context.update(factory(student, read_only=True))
        else:
            context.update(factory(student))
        if page == "daily" and context.get("challenge") is None:
            task = curated_try_tasks(student).first()
            if task is not None:
                tag = task.skill_tags.select_related("node").first()
                context.update({
                    "challenge": SimpleNamespace(
                        assignment=task,
                        assignment_id=task.pk,
                        title="Задание дня",
                        description="",
                    ),
                    "node": tag.node if tag else None,
                    "reward_xp": 20,
                })
        if page == "dashboard" and context.get("daily") is None:
            task = curated_try_tasks(student).first()
            if task is not None:
                context["daily"] = {
                    "title": task.title,
                    "solved": False,
                    "reward_xp": 20,
                    "reward_coins": 0,
                    "time_left": "сегодня",
                }
    else:
        template_name = PAGE_CONFIG[page][0]
    return cached_showcase_render(
        request,
        template_name,
        context,
        demo=demo,
        chrome_student=student,
    )


@ensure_csrf_cookie
@require_GET
def demo_mock_result(request):
    student = showcase_student()
    demo = demo_payload("student", student)
    context = {"student": student, "demo": demo, "demo_preparing": student is None}
    if student is not None:
        result = MockExamResult.objects.filter(
            student=student,
            exam__is_showcase=True,
            status=MockExamResult.Status.COMPLETED,
        ).order_by("-completed_at").first()
        if result is not None:
            context.update(web_services.mock_result_context(student, result.pk))
        else:
            context["demo_preparing"] = True
    return cached_showcase_render(
        request,
        "mock_result.html",
        context,
        demo=demo,
        chrome_student=student,
    )


@ensure_csrf_cookie
@require_GET
def demo_parent(request):
    parent = showcase_parent()
    student = parent.children.first() if parent is not None else None
    demo = demo_payload("parent", student)
    if parent is not None:
        demo["account_name"] = parent.user.get_full_name() or parent.user.username
    context = {
        "parent": parent,
        "demo": demo,
        "demo_preparing": parent is None or student is None,
    }
    if parent is not None and student is not None:
        context.update(web_services.parent_context(parent, read_only=True))
    return cached_showcase_render(
        request,
        "parent_dashboard.html",
        context,
        demo=demo,
        chrome_student=student,
    )


class CheckSerializer(serializers.Serializer):
    assignment = serializers.IntegerField(min_value=1)
    answer = serializers.CharField(max_length=500, allow_blank=True)


@method_decorator(csrf_protect, name="dispatch")
class DemoCheckView(views.APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "demo_check"

    def post(self, request):
        serializer = CheckSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        student = showcase_student()
        assignment_id = serializer.validated_data["assignment"]
        if student is None or assignment_id not in allowed_assignment_ids(student):
            return Response({"detail": "Задание не найдено."}, status=status.HTTP_404_NOT_FOUND)
        assignment = Assignment.objects.filter(
            pk=assignment_id, exam_part=Assignment.Part.PART1
        ).first()
        if assignment is None:
            return Response({"detail": "Задание не найдено."}, status=status.HTTP_404_NOT_FOUND)
        result = assignment.check_answer(serializer.validated_data["answer"])
        if result is None:
            return Response({"correct": False, "message": "Не удалось разобрать запись ответа."})
        return Response({
            "correct": bool(result),
            "message": "Верно." if result else "Пока неверно. Проверьте запись и попробуйте ещё раз.",
        })

    def get(self, request):
        return HttpResponseNotAllowed(["POST"])


# ---------- Бесплатные уроки: разбор демоверсии ЕГЭ ----------

def _demo_lesson_or_404(number: int):
    from django.http import Http404

    from .demo_lessons import DEMO_LESSONS_BY_NUMBER

    lesson = DEMO_LESSONS_BY_NUMBER.get(number)
    if lesson is None:
        raise Http404
    return lesson


def _demo_lesson_context():
    student = showcase_student()
    demo = demo_payload("student", student)
    # Без ученицы-примера уроки всё равно работают: им нужна только шапка демо.
    return student, demo


@ensure_csrf_cookie
@require_GET
def demo_lessons(request):
    from .demo_lessons import DEMO_LESSONS

    student, demo = _demo_lesson_context()
    return cached_showcase_render(
        request,
        "demo_lessons.html",
        {"student": student, "demo": demo, "lessons": DEMO_LESSONS},
        demo=demo,
        chrome_student=student,
    )


@ensure_csrf_cookie
@require_GET
def demo_lesson(request, number: int):
    from .demo_lessons import DEMO_LESSONS

    lesson = _demo_lesson_or_404(number)
    student, demo = _demo_lesson_context()
    numbers = [item.number for item in DEMO_LESSONS]
    index = numbers.index(number)
    return cached_showcase_render(
        request,
        "demo_lesson.html",
        {
            "student": student,
            "demo": demo,
            "lesson": lesson,
            "previous": DEMO_LESSONS[index - 1] if index > 0 else None,
            "next": DEMO_LESSONS[index + 1] if index + 1 < len(DEMO_LESSONS) else None,
        },
        demo=demo,
        chrome_student=student,
    )


class DemoLessonPlaybackView(views.APIView):
    """GET /demo/api/lessons/<n>/playback/ — ссылка на фрагмент разбора.

    Тот же формат, что у ссылки обычного занятия: плеер на странице собирает
    общий код app.js. Подпись Kinescope работает и для гостя — без ученика в
    токене.
    """

    permission_classes = [AllowAny]

    def get(self, request, number: int):
        from apps.content.video import kinescope_link

        lesson = _demo_lesson_or_404(number)
        if not lesson.video_id:
            return Response({"detail": "Фрагмент разбора ещё не загружен."}, status=status.HTTP_404_NOT_FOUND)
        link = kinescope_link(
            SimpleNamespace(video_url=lesson.video_url, video_provider="kinescope"), None
        )
        return Response(link.as_dict())


class DemoLessonCheckSerializer(serializers.Serializer):
    answer = serializers.CharField(max_length=500, allow_blank=True)


@method_decorator(csrf_protect, name="dispatch")
class DemoLessonCheckView(views.APIView):
    """POST /demo/api/lessons/<n>/check/ — проверка ответа без записи попытки."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "demo_check"

    def post(self, request, number: int):
        lesson = _demo_lesson_or_404(number)
        if not lesson.checkable:
            return Response({"detail": "Задание второй части в демо не проверяется."}, status=status.HTTP_404_NOT_FOUND)
        serializer = DemoLessonCheckSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # Та же нормализация, что у задач банка: запятая и точка, пробелы, знак.
        task = Assignment(correct_answer=lesson.answer, answer_type=Assignment.AnswerType.NUMBER)
        result = task.check_answer(serializer.validated_data["answer"])
        if result is None:
            return Response({"correct": None, "message": "Не удалось разобрать запись ответа."})
        return Response({
            "correct": bool(result),
            "message": "Верно." if result else "Пока неверно. Посмотрите разбор ещё раз и попробуйте снова.",
        })
