from django.contrib import admin
from django.utils.html import format_html

from .models import (
    Assignment,
    AssignmentSkillTag,
    ConspectPage,
    Lesson,
    SolutionPath,
    SolutionStep,
    TheoryBlock,
    TheoryQuestion,
)


class TheoryBlockInline(admin.TabularInline):
    model = TheoryBlock
    extra = 1


class ConspectPageInline(admin.TabularInline):
    model = ConspectPage
    fields = ["source_key", "source_page", "order", "image_link"]
    readonly_fields = ["source_key", "source_page", "order", "image_link"]
    extra = 0
    can_delete = False
    verbose_name = "страница конспекта"
    verbose_name_plural = "Страницы конспекта"

    @admin.display(description="Файл")
    def image_link(self, obj):
        if not obj.image:
            return "—"
        return format_html('<a href="{}">Открыть файл</a>', obj.image.url)


class SkillTagInline(admin.TabularInline):
    model = AssignmentSkillTag
    extra = 1


class SolutionPathInline(admin.TabularInline):
    model = SolutionPath
    fields = ["code", "title", "path_type", "selection_method", "is_active", "order"]
    extra = 0
    show_change_link = True
    verbose_name = "путь решения"
    verbose_name_plural = "Пути решения"


class SolutionStepInline(admin.TabularInline):
    model = SolutionStep
    fields = ["order", "stage", "node", "role", "signal", "is_required", "description"]
    autocomplete_fields = ["node"]
    extra = 1
    verbose_name = "шаг пути"
    verbose_name_plural = "Шаги пути"


@admin.register(Lesson)
class LessonAdmin(admin.ModelAdmin):
    list_display = ["title", "node", "order", "has_video"]
    search_fields = ["title", "node__title", "node__code"]
    fields = ["node", "title", "order", "video_url", "video_duration_minutes"]
    inlines = [TheoryBlockInline, ConspectPageInline]

    @admin.display(boolean=True, description="Видео")
    def has_video(self, obj):
        return bool(obj.video_url)


@admin.register(Assignment)
class AssignmentAdmin(admin.ModelAdmin):
    list_display = ["title", "source_ref", "exam_part", "answer_type", "difficulty", "max_score"]
    list_filter = ["exam_part", "answer_type"]
    search_fields = ["title", "statement", "source_ref"]
    readonly_fields = ["source_ref"]
    inlines = [SkillTagInline, SolutionPathInline]


admin.site.register(TheoryBlock)
admin.site.register(AssignmentSkillTag)


@admin.register(SolutionPath)
class SolutionPathAdmin(admin.ModelAdmin):
    list_display = ["code", "title", "assignment", "path_type", "is_active"]
    list_filter = ["path_type", "is_active"]
    search_fields = ["code", "title", "assignment__title"]
    autocomplete_fields = ["assignment"]
    inlines = [SolutionStepInline]


@admin.register(TheoryQuestion)
class TheoryQuestionAdmin(admin.ModelAdmin):
    """Банк вопросов арены, который наполняют методисты."""

    list_display = ["short_prompt", "cluster", "difficulty", "answer_format",
                    "correct_answer", "in_quiz", "is_active"]
    list_filter = ["cluster", "difficulty", "answer_format", "is_active"]
    search_fields = ["prompt", "correct_answer"]
    autocomplete_fields = ["node"]

    @admin.display(description="Вопрос")
    def short_prompt(self, obj):
        return obj.prompt[:70]

    @admin.display(boolean=True, description="В квизе")
    def in_quiz(self, obj):
        return len(obj.options or []) == 4
