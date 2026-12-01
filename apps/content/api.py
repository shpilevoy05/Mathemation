from rest_framework import permissions, serializers, views, viewsets
from apps.billing.access import Feature
from apps.billing.gate import HasFeature
from .visibility import can_preview_content, visible_assignments
from rest_framework.response import Response

from .models import Assignment, ConspectPage, Lesson, TheoryBlock
from .materials import published_learning_materials


class TheoryBlockSerializer(serializers.ModelSerializer):
    class Meta:
        model = TheoryBlock
        fields = ["id", "title", "body", "order"]


class ConspectPageSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()

    class Meta:
        model = ConspectPage
        fields = ["id", "image_url", "source_key", "source_page", "order"]

    def get_image_url(self, page):
        return page.image.url if page.image else ""


class AssignmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Assignment
        # correct_answer intentionally excluded from API output.
        fields = [
            "id", "title", "statement", "image_url", "image_alt", "exam_part",
            "difficulty", "max_score", "lesson",
        ]


class LessonSerializer(serializers.ModelSerializer):
    theory_blocks = serializers.SerializerMethodField()
    conspect_pages = serializers.SerializerMethodField()
    assignments = AssignmentSerializer(many=True, read_only=True)

    class Meta:
        model = Lesson
        fields = [
            "id", "title", "order", "node", "theory_blocks", "conspect_pages",
            "assignments",
        ]

    def _node_materials(self, lesson):
        cache = getattr(self, "_materials_by_node", None)
        if cache is None:
            cache = self._materials_by_node = {}
        if lesson.node_id not in cache:
            cache[lesson.node_id] = published_learning_materials(lesson.node)
        return cache[lesson.node_id]

    def get_theory_blocks(self, lesson):
        # Методист сохраняет прежнюю возможность предпросмотра черновика; для
        # ученика queryset содержит только опубликованные уроки.
        if lesson.status != Lesson.Status.PUBLISHED:
            blocks = lesson.theory_blocks.all()
        else:
            blocks = [
                block for block in self._node_materials(lesson)["theory_blocks"]
                if block.lesson_id == lesson.id
            ]
        return TheoryBlockSerializer(blocks, many=True).data

    def get_conspect_pages(self, lesson):
        if lesson.status != Lesson.Status.PUBLISHED:
            pages = lesson.conspect_pages.all()
        else:
            pages = [
                page for page in self._node_materials(lesson)["conspect_pages"]
                if page.lesson_id == lesson.id
            ]
        return ConspectPageSerializer(pages, many=True).data


class LessonViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Lesson.objects.prefetch_related(
        "theory_blocks", "conspect_pages", "assignments"
    )
    serializer_class = LessonSerializer
    permission_classes = [permissions.IsAuthenticated, HasFeature]
    feature = Feature.LESSONS

    def get_queryset(self):
        queryset = super().get_queryset()
        return queryset if can_preview_content(self.request.user) else queryset.filter(status=Lesson.Status.PUBLISHED)


class AssignmentViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Assignment.objects.all()
    serializer_class = AssignmentSerializer
    permission_classes = [permissions.IsAuthenticated, HasFeature]
    feature = Feature.PRACTICE

    def get_queryset(self):
        return super().get_queryset() if can_preview_content(self.request.user) else visible_assignments()


class TrackView(views.APIView):
    """«Дорожка» как в Дуолинго: темы разделены цветами, внутри — точки
    уроков и практики, отдельные точки отработки в конце темы и пробников."""

    def get(self, request):
        from apps.accounts.api import get_student
        from apps.knowledge.models import TopicCluster
        from apps.knowledge.services import node_states
        from apps.mocks.models import MockExam
        from apps.practice.models import MistakeBacklogItem

        student = get_student(request)
        states = node_states(student)
        open_mistake_nodes = set(
            MistakeBacklogItem.objects.filter(
                student=student,
                status__in=MistakeBacklogItem.active_statuses(),
            ).values_list("assignment__skill_tags__node_id", flat=True)
        )

        track = []
        for cluster in TopicCluster.objects.prefetch_related("nodes__lessons"):
            points = []
            cluster_has_mistakes = False
            for node in cluster.nodes.all():
                s = states.get(node.id, {})
                state = s.get("state", "locked")
                for lesson in node.lessons.filter(status=Lesson.Status.PUBLISHED):
                    points.append({
                        "type": "lesson",
                        "lesson_id": lesson.id,
                        "node_id": node.id,
                        "title": lesson.title,
                        "state": state,
                    })
                points.append({
                    "type": "practice",
                    "node_id": node.id,
                    "title": f"Практика: {node.title}",
                    "state": state,
                })
                if node.id in open_mistake_nodes:
                    cluster_has_mistakes = True
            if cluster_has_mistakes:
                points.append({
                    "type": "review",
                    "title": f"Отработка ошибок: {cluster.title}",
                    "state": "available",
                })
            track.append({
                "cluster_id": cluster.id,
                "title": cluster.title,
                "color": cluster.color,
                "points": points,
            })

        mocks = [
            {"type": "mock", "mock_id": m.id, "title": m.title}
            for m in MockExam.objects.filter(is_active=True, is_showcase=False)
        ]
        return Response({"track": track, "mock_points": mocks})
