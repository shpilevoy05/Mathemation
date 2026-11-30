from django.contrib import admin

from .models import SignupAttribution


@admin.register(SignupAttribution)
class SignupAttributionAdmin(admin.ModelAdmin):
    """Регистрации по посадочным и кампаниям.

    Фильтр «посадочная» и строка «N результатов» над списком — это и есть
    счётчик регистраций варианта. Визиты, отказы и цели по кликам — в Метрике.
    """

    list_display = (
        "created_at",
        "user",
        "landing",
        "utm_source",
        "utm_campaign",
        "utm_content",
        "has_yclid",
    )
    list_filter = ("landing", "utm_source", "utm_medium", "created_at")
    search_fields = ("utm_campaign", "utm_content", "utm_term", "user__username")
    date_hierarchy = "created_at"
    list_select_related = ("user",)
    readonly_fields = [field.name for field in SignupAttribution._meta.fields]

    @admin.display(boolean=True, description="клик Директа")
    def has_yclid(self, obj):
        return bool(obj.yclid)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
