from django.db import models


ERROR_TYPE_LABELS = {
    "algebraic_slip": "алгебраическая ошибка",
    "arithmetic_slip": "арифметическая ошибка",
    "wrong_method": "неверный метод",
    "incomplete_argument": "неполное обоснование",
    "rubric_miss": "потеря критерия ФИПИ",
    "graph_misread": "неверно прочитан график",
    "misread_condition": "неверно прочитано условие",
    "unknown": "тип уточняется",
}


class Attempt(models.Model):
    class Context(models.TextChoices):
        LESSON = "lesson"
        DIAGNOSTIC = "diagnostic"
        MOCK = "mock"
        REVIEW = "review"  # интервальная отработка ошибок
        # Партия в арене. Ответы пишутся в журнал, но освоение не двигают:
        # скорость под таймером — не то же самое, что понимание темы.
        ARENA = "arena"

    student = models.ForeignKey(
        "accounts.StudentProfile", on_delete=models.CASCADE, related_name="attempts"
    )
    assignment = models.ForeignKey(
        "content.Assignment", on_delete=models.CASCADE, related_name="attempts"
    )
    # Версия задания, которую видел ученик: условие правится, история — нет.
    assignment_version = models.ForeignKey(
        "content.AssignmentVersion", on_delete=models.PROTECT,
        null=True, blank=True, related_name="attempts",
    )
    context = models.CharField(max_length=16, choices=Context.choices, default=Context.LESSON)
    submitted_answer = models.CharField(max_length=500, blank=True)
    # None for part-2 attempts until expert review resolves them.
    is_correct = models.BooleanField(null=True)
    diagnostic_result = models.ForeignKey(
        "diagnostics.DiagnosticResult", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="attempts",
    )
    mock_result = models.ForeignKey(
        "mocks.MockExamResult", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="attempts",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Индексы под горячие выборки: без них ленты ученика и ночные
        # джобы читают таблицу целиком уже на первой тысяче учеников.
        indexes = [
            models.Index(fields=["student", "-created_at"], name="attempt_student_recent"),
            models.Index(fields=["student", "assignment", "is_correct"], name="attempt_solved"),
            models.Index(fields=["mock_result"], name="attempt_mock_result"),
        ]


class MistakeBacklogItem(models.Model):
    class Status(models.TextChoices):
        OPEN = "open"
        IN_REVIEW = "in_review"  # queued for spaced repetition
        RESOLVED = "resolved"
        MERGED = "merged"  # superseded duplicate retained for history

    class ErrorType(models.TextChoices):
        ALGEBRAIC_SLIP = "algebraic_slip"
        ARITHMETIC_SLIP = "arithmetic_slip"
        WRONG_METHOD = "wrong_method"
        INCOMPLETE_ARGUMENT = "incomplete_argument"
        RUBRIC_MISS = "rubric_miss"
        GRAPH_MISREAD = "graph_misread"
        MISREAD_CONDITION = "misread_condition"
        UNKNOWN = "unknown"

    student = models.ForeignKey(
        "accounts.StudentProfile", on_delete=models.CASCADE, related_name="mistake_backlog"
    )
    assignment = models.ForeignKey("content.Assignment", on_delete=models.CASCADE)
    node = models.ForeignKey("knowledge.KnowledgeNode", on_delete=models.CASCADE)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    error_count = models.PositiveSmallIntegerField(default=1)
    error_type = models.CharField(
        max_length=32,
        choices=ErrorType.choices,
        default=ErrorType.UNKNOWN,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["student", "assignment"],
                condition=models.Q(status__in=["open", "in_review"]),
                name="uniq_open_backlog_student_assignment",
            )
        ]

    @classmethod
    def active_statuses(cls):
        return (cls.Status.OPEN, cls.Status.IN_REVIEW)

    @classmethod
    def closed_statuses(cls):
        return (cls.Status.RESOLVED, cls.Status.MERGED)


class ReviewSchedule(models.Model):
    """Интервальный повтор для одного пункта backlog: 1/3/7/30 дней."""

    class Status(models.TextChoices):
        PENDING = "pending"
        COMPLETED = "completed"
        MISSED = "missed"
        CANCELLED = "cancelled"

    backlog_item = models.ForeignKey(
        MistakeBacklogItem, on_delete=models.CASCADE, related_name="reviews"
    )
    assignment = models.ForeignKey(
        "content.Assignment", on_delete=models.PROTECT, null=True, blank=True,
        related_name="scheduled_reviews",
        help_text="Аналогичная задача; null означает исходную задачу карточки.",
    )
    interval_days = models.PositiveSmallIntegerField()
    due_date = models.DateField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)

    class Meta:
        ordering = ["due_date"]
        # Индексы под горячие выборки: без них ленты ученика и ночные
        # джобы читают таблицу целиком уже на первой тысяче учеников.
        indexes = [
            models.Index(fields=["status", "due_date"], name="review_due_queue"),
        ]
