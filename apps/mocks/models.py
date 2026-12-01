from datetime import timedelta

from django.db import models


class MockExam(models.Model):
    class Kind(models.TextChoices):
        FULL = "full", "Полный пробник"
        PART1_VARIANT = "part1_variant", "Вариант части 1"

    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.FULL)
    assignments = models.ManyToManyField("content.Assignment", related_name="mock_exams")
    # Таймер в формате ЕГЭ (3 ч 55 мин).
    duration_minutes = models.PositiveSmallIntegerField(default=235)
    is_active = models.BooleanField(default=True)
    is_showcase = models.BooleanField(default=False)

    def __str__(self):
        return self.title


class MockExamResult(models.Model):
    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress"
        # Part 1 checked automatically; part 2 may still be with an expert.
        PART1_CHECKED = "part1_checked"
        COMPLETED = "completed"

    student = models.ForeignKey(
        "accounts.StudentProfile", on_delete=models.CASCADE, related_name="mock_results"
    )
    exam = models.ForeignKey(MockExam, on_delete=models.CASCADE, related_name="results")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.IN_PROGRESS)
    primary_score = models.PositiveSmallIntegerField(default=0)  # часть 1
    part2_primary_score = models.PositiveSmallIntegerField(default=0)  # по вердиктам экспертов
    scaled_score = models.PositiveSmallIntegerField(null=True, blank=True)  # 0-100
    time_expired = models.BooleanField(default=False)  # сдан после дедлайна таймера
    draft_answers = models.JSONField(default=dict, blank=True)
    draft_saved_at = models.DateTimeField(null=True, blank=True)
    draft_revision = models.PositiveIntegerField(default=0)
    forecast_at_start = models.JSONField(default=dict, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    @property
    def deadline(self):
        return self.started_at + timedelta(minutes=self.exam.duration_minutes)

    @property
    def total_primary_score(self) -> int:
        return self.primary_score + self.part2_primary_score
