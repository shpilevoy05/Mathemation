"""Этапы занятия и конспект для печати."""

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from rest_framework import permissions, views
from rest_framework.response import Response

from apps.accounts.api import get_student
from apps.billing.access import Feature
from apps.billing.gate import HasFeature, require_feature
from apps.knowledge.models import KnowledgeNode

from .lessons import (
    lesson_stages,
    mark_material_viewed,
    mark_summary_downloaded,
)
from .materials import published_learning_materials


def _page_payload(page) -> dict:
    return {
        "id": page.id,
        "image_url": page.image.url if page.image else "",
        "source_key": page.source_key,
        "source_page": page.source_page,
        "order": page.order,
    }


def _stage_payload(student, node) -> dict:
    stages = lesson_stages(student, node)
    materials = published_learning_materials(node)
    return {
        "node_id": node.id,
        "stages": [
            {key: value for key, value in stage.items() if key != "detail"}
            for stage in stages
        ],
        "is_complete": all(stage["is_done"] for stage in stages),
        "theory_blocks": [
            {
                "id": block.id,
                "title": block.title,
                "body": block.body,
                "order": block.order,
            }
            for block in materials["theory_blocks"]
        ],
        "conspect_pages": [
            _page_payload(page) for page in materials["conspect_pages"]
        ],
    }


class LessonStageView(views.APIView):
    """GET — состояние этапов, POST — отметить материал просмотренным."""

    permission_classes = [permissions.IsAuthenticated, HasFeature]
    feature = Feature.LESSONS

    def get(self, request, node_id: int):
        student = get_student(request)
        node = get_object_or_404(KnowledgeNode, pk=node_id)
        return Response(_stage_payload(student, node))

    def post(self, request, node_id: int):
        student = get_student(request)
        node = get_object_or_404(KnowledgeNode, pk=node_id)
        mark_material_viewed(student, node)
        return Response(_stage_payload(student, node))


@login_required
@require_feature(Feature.LESSONS)
def lesson_summary(request, node_id: int):
    """Конспект занятия для печати: слайды методиста и текст конспекта.

    Файл .md убран по решению продукта. PDF ученик получает через «Сохранить
    как PDF» в браузере: с ?pdf=1 окно сохранения открывается само.
    Доступ только ученику: конспект — часть оплаченного продукта, и раздавать
    его анонимно нельзя.
    """
    student = getattr(request.user, "student_profile", None)
    if student is None:
        raise Http404
    node = get_object_or_404(KnowledgeNode, pk=node_id)
    materials = published_learning_materials(node)
    if materials["conspect_pages"] or materials["theory_blocks"]:
        mark_summary_downloaded(student, node)
    return render(request, "lesson_print.html", {
        "node": node,
        "pages": materials["conspect_pages"],
        "theory_blocks": materials["theory_blocks"],
    })
