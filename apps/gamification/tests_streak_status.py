from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from apps.accounts.models import StudentProfile
from apps.gamification.models import GamificationProfile
from apps.gamification.services import streak_status


@override_settings(STREAK_MODE="daily")
class StreakStatusTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username="streaker", password="x", role="student")
        self.student = StudentProfile.objects.create(user=user)
        self.profile, _ = GamificationProfile.objects.get_or_create(student=self.student)

    def test_label_is_declined(self):
        cases = {0: "0 дней", 1: "1 день", 2: "2 дня", 5: "5 дней", 11: "11 дней", 21: "21 день", 24: "24 дня"}
        for count, label in cases.items():
            with self.subTest(count=count):
                self.profile.streak_current = count
                self.profile.save()
                self.student.refresh_from_db()
                self.assertEqual(streak_status(self.student)["label"], label)

    def test_grey_until_practised_today(self):
        today = date(2026, 12, 1)
        self.profile.streak_current = 4
        self.profile.streak_period_anchor = today - timedelta(days=1)
        self.profile.save()
        self.assertFalse(streak_status(self.student, today=today)["active"])
        self.profile.streak_period_anchor = today
        self.profile.save()
        self.student.refresh_from_db()
        self.assertTrue(streak_status(self.student, today=today)["active"])
