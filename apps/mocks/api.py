from django.shortcuts import get_object_or_404
from rest_framework import permissions, views
from rest_framework.response import Response

from apps.accounts.api import get_student
from apps.billing.access import Feature
from apps.billing.gate import HasFeature
from apps.content.api import AssignmentSerializer
from apps.content.models import Assignment

from .models import MockExam, MockExamResult
from .services import MockDeadlineExpired, start_mock, submit_mock, save_draft


class MockListView(views.APIView):
    def get(self, request):
        return Response([
            {
                "id": m.id,
                "title": m.title,
                "kind": m.kind,
                "duration_minutes": m.duration_minutes,
            }
            for m in MockExam.objects.filter(is_active=True, is_showcase=False)
        ])


class StartMockView(views.APIView):
    permission_classes = [permissions.IsAuthenticated, HasFeature]
    feature = Feature.MOCKS

    def post(self, request, exam_id):
        student = get_student(request)
        exam = get_object_or_404(
            MockExam, pk=exam_id, is_active=True, is_showcase=False
        )
        result = start_mock(student, exam)
        return Response({
            "result_id": result.id,
            "duration_minutes": exam.duration_minutes,
            "deadline": result.deadline,
            "assignments": AssignmentSerializer(exam.assignments.all(), many=True).data,
        }, status=201)


class SubmitMockView(views.APIView):
    """POST {"answers": {"<assignment_id>": "ответ"}} — auto-checks part 1.

    Part-2 solutions go separately through /api/expert-reviews/.
    """

    permission_classes = [permissions.IsAuthenticated, HasFeature]
    feature = Feature.MOCKS

    def post(self, request, result_id):
        student = get_student(request)
        result = get_object_or_404(
            MockExamResult, pk=result_id, student=student,
        )
        answers = request.data.get("answers", {})
        try:
            submit_mock(result, answers)
        except MockDeadlineExpired as exc:
            return Response({"detail": str(exc)}, status=409)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response({
            "primary_score": result.primary_score,
            "scaled_score": result.scaled_score,
            "status": result.status,
            "time_expired": result.time_expired,
        })


class MockDraftView(views.APIView):
    permission_classes = [permissions.IsAuthenticated, HasFeature]
    feature = Feature.MOCKS

    def get(self, request, result_id):
        result = get_object_or_404(MockExamResult, pk=result_id, student=get_student(request))
        return Response({"answers": result.draft_answers, "revision": result.draft_revision, "saved_at": result.draft_saved_at})

    def post(self, request, result_id):
        result = get_object_or_404(MockExamResult, pk=result_id, student=get_student(request))
        try:
            save_draft(result, request.data.get("answers", {}), request.data.get("revision"))
        except MockDeadlineExpired as exc:
            return Response({"detail": str(exc)}, status=409)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response({"revision": result.draft_revision, "saved_at": result.draft_saved_at})
