from django.contrib import admin

from .models import MockExam, MockExamResult

@admin.register(MockExam)
class MockExamAdmin(admin.ModelAdmin):
    list_display = ["title", "kind", "duration_minutes", "is_active"]
    list_filter = ["kind", "is_active"]

    def get_queryset(self, request):
        return super().get_queryset(request).filter(is_showcase=False)


@admin.register(MockExamResult)
class MockExamResultAdmin(admin.ModelAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request).filter(exam__is_showcase=False)
