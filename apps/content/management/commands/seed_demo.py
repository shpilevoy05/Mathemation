"""Тестовые учётные записи поверх методических материалов.

Команда идемпотентно загружает граф ``ege2027``, профиль экзамена и прочие
production-справочники, методический банк WBS, а затем создаёт учётки для
ручного тестирования. Учебный контент берётся только из материалов методиста:
команда не придумывает узлы, уроки, задачи, диагностики, пробники или вопросы
арены и не создаёт демонстрационную учебную активность.
"""

from datetime import timedelta

from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import ParentProfile, StudentProfile, User
from apps.content.reference_data import seed_reference_data
from apps.content.task12_lessons import load_task12_lessons
from apps.content.wbs_loader import load_wbs_assignments
from apps.gamification.services import generate_weekly_quests
from apps.knowledge.markup_loader import load_markup
from apps.knowledge.models import KnowledgeNode
from apps.planning.services import assign_trajectory, build_study_plan, get_active_plan


class Command(BaseCommand):
    help = "Загружает методические материалы и создаёт тестовые учётки."

    @transaction.atomic
    def handle(self, *args, **options):
        load_markup("ege2027", dry_run=False, prune=False)
        profile, _reference_report = seed_reference_data()
        assignments_report = load_wbs_assignments()
        load_task12_lessons()
        call_command("load_entry_diagnostic", stdout=self.stdout)

        student_user = self._user("student", User.Role.STUDENT)
        student, _ = StudentProfile.objects.get_or_create(
            user=student_user,
            defaults={
                "target_score": 84,
                "weekly_hours": 8,
                "exam_date": timezone.localdate() + timedelta(days=180),
            },
        )
        assign_trajectory(student, student.target_score)
        if get_active_plan(student) is None:
            build_study_plan(student, reason="seed_demo")
        generate_weekly_quests(student)

        parent_user = self._user("parent", User.Role.PARENT)
        parent, _ = ParentProfile.objects.get_or_create(user=parent_user)
        parent.children.add(student)

        self._staff_user("expert", User.Role.EXPERT, "Эксперты")
        self._staff_user("methodist", User.Role.METHODIST, "Методисты")
        self._staff_user("smm", User.Role.SMM, "SMM")

        if options.get("verbosity", 1) < 1:
            return
        self.stdout.write(
            self.style.SUCCESS(
                f"Методические материалы и тестовые учётки готовы: "
                f"{KnowledgeNode.objects.count()} узлов, "
                f"{assignments_report.created} новых и "
                f"{assignments_report.updated} обновлённых WBS-задач, "
                f"профиль экзамена {profile.year} "
                f"({profile.tasks.count()} заданий). "
                "Пользователи: student / parent / expert / methodist / smm "
                "(пароль demo12345)."
            )
        )

    @staticmethod
    def _user(username: str, role: str, *, is_staff: bool = False) -> User:
        user, created = User.objects.get_or_create(
            username=username,
            defaults={"role": role, "is_staff": is_staff},
        )
        changed = []
        if user.role != role:
            user.role = role
            changed.append("role")
        if user.is_staff != is_staff:
            user.is_staff = is_staff
            changed.append("is_staff")
        if created:
            user.set_password("demo12345")
            changed.append("password")
        if changed:
            user.save(update_fields=changed)
        return user

    def _staff_user(self, username: str, role: str, group_name: str) -> User:
        user = self._user(username, role, is_staff=True)
        user.groups.add(Group.objects.get(name=group_name))
        return user
