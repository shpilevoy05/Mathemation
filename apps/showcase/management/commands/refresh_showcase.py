from datetime import datetime, time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import ParentProfile, StudentProfile, User
from apps.arena.models import ArenaProfile, Match, MatchParticipant
from apps.content.models import (
    Assignment,
    SolutionPath,
    SolutionStep,
)
from apps.content.wbs_assignments import ASSIGNMENTS as WBS_ASSIGNMENTS
from apps.content.wbs_task_bank import TASKS as WBS_TASKS
from apps.diagnostics.entry_set import ENTRY_DIAGNOSTIC_TITLE, TASK_REFS
from apps.diagnostics.models import DiagnosticResult, DiagnosticTest
from apps.economy.models import ShopItem
from apps.economy.services import equip, purchase
from apps.events.models import Event
from apps.events.services import log_event
from apps.exams.services import active_exam_profile
from apps.expert_review.models import ExpertReviewRequest, SolutionStepMark
from apps.expert_review.services import finish_review
from apps.gamification.leagues import fill_cohort, season_bounds
from apps.gamification.models import (
    GamificationProfile,
    League,
    LeagueCohort,
    LeagueMember,
    LeagueSeason,
    WeeklyQuest,
)
from apps.gamification.services import award_xp, generate_weekly_quests, level_for_xp
from apps.knowledge.models import KnowledgeNode, SkillMastery
from apps.mocks.models import MockExam, MockExamResult
from apps.mocks.services import forecast_snapshot
from apps.planning.models import StudyPlan, StudyPlanItem, Trajectory
from apps.practice.models import Attempt, MistakeBacklogItem, ReviewSchedule
from apps.progress.models import ParentReport, ProgressSnapshot
from apps.progress.services import ceiling_forecast, forecast_interval, primary_to_scaled
from apps.showcase.services import rebuild_showcase_cache

# Номер когорты демо-лиги: далеко за пределами настоящих когорт, но внутри
# PositiveSmallIntegerField (до 32767). PostgreSQL отвергает больше, а SQLite
# молча принимал прежние 65000 — ошибка всплыла только на первой выкладке.
SHOWCASE_COHORT_INDEX = 32000


def _moment(day, hour=18):
    return timezone.make_aware(datetime.combine(day, time(hour=hour)))


class Command(BaseCommand):
    help = "Идемпотентно пересоздаёт публичные данные Ани и Ольги."

    def handle(self, *args, **options):
        self._refresh()
        try:
            _version, page_count, elapsed = rebuild_showcase_cache()
        except Exception as exc:
            message = (
                "Данные витрины обновлены, но прогреть кеш не удалось: "
                f"{exc}"
            )
            self.stderr.write(self.style.ERROR(message))
            raise CommandError(message) from exc
        self.stdout.write(
            self.style.SUCCESS(
                f"Showcase cache warmed: {page_count} pages in {elapsed:.3f}s"
            )
        )

    @transaction.atomic
    def _refresh(self):
        today = timezone.localdate()
        self._delete_previous()
        cleaned = self._cleanup_legacy_shared_content()
        self.stdout.write(
            "Showcase cleanup: "
            f"assignments={cleaned['assignments']}, "
            f"solution_paths={cleaned['solution_paths']}, "
            f"mock_exams={cleaned['mock_exams']}, "
            f"trajectories={cleaned['trajectories']}"
        )

        trajectory = self._trajectory()
        wbs_refs = {
            item["wbs_id"] for item in (*WBS_ASSIGNMENTS, *WBS_TASKS)
        }
        part1 = list(
            Assignment.objects.filter(
                exam_part=Assignment.Part.PART1,
                source_ref__in=wbs_refs,
                skill_tags__isnull=False,
            )
            .exclude(correct_answer="")
            .prefetch_related("skill_tags__node")
            .distinct()
            .order_by("difficulty", "pk")
        )
        part2 = list(
            Assignment.objects.filter(
                exam_part=Assignment.Part.PART2,
            )
            .prefetch_related("skill_tags__node", "solution_paths__steps")
            .distinct()
            .order_by("difficulty", "pk")
        )
        nodes = list(
            KnowledgeNode.objects.exclude(node_type=KnowledgeNode.NodeType.GROUP)
            .order_by("cluster__order", "order", "pk")
        )
        if len(part1) < 8 or len(nodes) < 8:
            raise CommandError(
                "Недостаточно данных ege2027/WBS: "
                f"часть 1 — {len(part1)}, часть 2 — {len(part2)}, навыки — {len(nodes)}. "
                "Сначала загрузите граф и банк задач."
            )

        student = self._student(today)
        self._parent(student)
        diagnostic, diagnostic_attempts = self._diagnostic(
            student, part1, today
        )
        practice_attempts = self._practice(
            student, part1, diagnostic, today
        )
        mastery_nodes = self._mastery(student, part1, nodes, today)
        plan = self._plan(student, mastery_nodes or nodes, trajectory, today)
        mock_result = self._mock(student, part1, part2, today)
        student.refresh_from_db()
        self._backlog(student, part1, today)
        self._gamification(student, today)
        self._economy(student)
        self._arena(student, today)
        self._league(student, today)
        self._snapshots_and_report(student, today)

        attempts = Attempt.objects.filter(student=student).count()
        forecast = forecast_interval(student)["scaled"]
        ceiling = ceiling_forecast(student)["ceiling_score"]
        mastered = SkillMastery.objects.filter(
            student=student, status=SkillMastery.Status.MASTERED
        ).count()
        decayed = SkillMastery.objects.filter(
            student=student, status=SkillMastery.Status.DECAYED
        ).count()
        in_progress = SkillMastery.objects.filter(
            student=student,
            status__in=(
                SkillMastery.Status.IN_PROGRESS,
                SkillMastery.Status.PRACTICED,
            ),
        ).count()
        backlog = MistakeBacklogItem.objects.filter(
            student=student,
            status__in=MistakeBacklogItem.active_statuses(),
        ).count()
        today_plan = plan.items.filter(due_date=today).count()
        self.stdout.write(
            self.style.SUCCESS(
                "Showcase summary: "
                f"attempts={attempts}, forecast={forecast}, ceiling={ceiling}, "
                f"mastered={mastered}, in-progress={in_progress}, "
                f"decayed={decayed}, backlog={backlog}, today-plan={today_plan}"
            )
        )

    @staticmethod
    def _delete_previous():
        user_ids = list(
            StudentProfile.objects.filter(is_showcase=True).values_list(
                "user_id", flat=True
            )
        )
        user_ids += list(
            ParentProfile.objects.filter(is_showcase=True).values_list(
                "user_id", flat=True
            )
        )
        User.objects.filter(pk__in=user_ids).delete()

    @staticmethod
    def _cleanup_legacy_shared_content():
        legacy_path = SolutionPath.objects.filter(code="showcase-reviewed-solution")
        SolutionStepMark.objects.filter(step__path__in=legacy_path).delete()
        solution_paths = legacy_path.count()
        legacy_path.delete()

        legacy_mocks = MockExam.objects.filter(title="Демонстрационный пробник 2027")
        mock_exams = legacy_mocks.count()
        legacy_mocks.delete()

        legacy_assignments = Assignment.objects.filter(
            source_ref__startswith="SHOWCASE-EGE-"
        )
        assignments = legacy_assignments.count()
        legacy_assignments.delete()

        legacy_trajectories = Trajectory.objects.filter(slug="showcase-80").exclude(
            study_plans__student__is_showcase=False
        )
        trajectories = legacy_trajectories.count()
        legacy_trajectories.delete()
        return {
            "assignments": assignments,
            "solution_paths": solution_paths,
            "mock_exams": mock_exams,
            "trajectories": trajectories,
        }

    @staticmethod
    def _trajectory():
        trajectory = Trajectory.objects.filter(
            target_min__lte=80, target_max__gte=80
        ).first() or Trajectory.objects.order_by("target_min").first()
        if trajectory is None:
            raise CommandError(
                "Нет траектории для витрины. Сначала загрузите методические траектории."
            )
        return trajectory

    @staticmethod
    def _student(today):
        user = User(
            username="showcase-anya",
            first_name="Аня",
            role=User.Role.STUDENT,
            is_active=True,
        )
        user.set_unusable_password()
        user.save()
        return StudentProfile.objects.create(
            user=user,
            is_showcase=True,
            target_score=80,
            start_score=52,
            weekly_hours=16,
            exam_date=today + timedelta(days=225),
            primary_calibration=8.5,
            primary_error_variance=9.0,
            calibration_samples=1,
        )

    @staticmethod
    def _parent(student):
        user = User(
            username="showcase-olga",
            first_name="Ольга",
            role=User.Role.PARENT,
            is_active=True,
        )
        user.set_unusable_password()
        user.save()
        parent = ParentProfile.objects.create(user=user, is_showcase=True)
        parent.children.add(student)
        return parent

    def _diagnostic(self, student, assignments, today):
        del assignments
        test = DiagnosticTest.objects.filter(title=ENTRY_DIAGNOSTIC_TITLE).first()
        canonical = {
            assignment.source_ref: assignment
            for assignment in Assignment.objects.filter(source_ref__in=TASK_REFS)
        }
        if test is None or set(canonical) != set(TASK_REFS):
            self._diagnostic_warning()
            return None, []
        test_refs = set(test.assignments.values_list("source_ref", flat=True))
        if not set(TASK_REFS).issubset(test_refs):
            self._diagnostic_warning()
            return None, []
        available = [canonical[source_ref] for source_ref in TASK_REFS]
        completed = today - timedelta(days=18)
        result = DiagnosticResult.objects.create(
            student=student,
            test=test,
            status=DiagnosticResult.Status.COMPLETED,
            primary_score=25,
            estimated_score=52,
            completed_at=_moment(completed, 19),
        )
        DiagnosticResult.objects.filter(pk=result.pk).update(
            started_at=_moment(completed, 16)
        )
        rows = []
        for index in range(38):
            assignment = available[index % len(available)]
            correct = (index * 17) % 38 < 25
            rows.append(
                self._record_attempt(
                    student,
                    assignment,
                    correct,
                    Attempt.Context.DIAGNOSTIC,
                    _moment(completed, 16 + index % 4),
                    diagnostic_result=result,
                )
            )
        log_event(
            Event.Type.DIAGNOSTIC_SUBMITTED,
            student=student,
            result_id=result.pk,
            correct=25,
            total=38,
        )
        return result, rows

    def _diagnostic_warning(self):
        self.stdout.write(
            self.style.WARNING(
                "Showcase warning: diagnostic=skipped "
                "(entry diagnostic or canonical assignments are missing)"
            )
        )

    @classmethod
    def _practice(cls, student, assignments, diagnostic, today):
        del diagnostic
        rows = []
        active_days = [days_ago for days_ago in range(16, -1, -1) if days_ago != 12]
        assignment_index = 0
        for day_index, days_ago in enumerate(active_days):
            # Six days ago is the full mock: its 15 attempts are added below.
            if days_ago == 6:
                continue
            correct_count = round(10 * (0.55 + 0.25 * day_index / 15))
            for index in range(10):
                assignment = assignments[assignment_index % len(assignments)]
                assignment_index += 1
                correct = (index * 3) % 10 < correct_count
                rows.append(
                    cls._record_attempt(
                        student,
                        assignment,
                        correct,
                        Attempt.Context.LESSON,
                        _moment(today - timedelta(days=days_ago), 17 + index % 4),
                    )
                )
        return rows

    @staticmethod
    def _record_attempt(
        student,
        assignment,
        correct,
        context,
        created_at,
        *,
        diagnostic_result=None,
        mock_result=None,
    ):
        attempt = Attempt.objects.create(
            student=student,
            assignment=assignment,
            context=context,
            submitted_answer=(
                assignment.correct_answer if correct else "__неверный_ответ__"
            ),
            is_correct=correct,
            diagnostic_result=diagnostic_result,
            mock_result=mock_result,
        )
        Attempt.objects.filter(pk=attempt.pk).update(created_at=created_at)
        event = log_event(
            Event.Type.ATTEMPT_SUBMITTED,
            student=student,
            assignment_id=assignment.pk,
            node_ids=list(
                assignment.skill_tags.values_list("node_id", flat=True)
            ),
            context=context,
            is_correct=correct,
        )
        Event.objects.filter(pk=event.pk).update(created_at=created_at)
        return attempt

    @staticmethod
    def _mastery(student, assignments, nodes, today):
        profile = active_exam_profile()
        node_ids = []
        if profile is not None:
            node_ids = list(
                dict.fromkeys(
                    profile.tasks.filter(exam_part=Assignment.Part.PART1)
                    .exclude(skills__node_id=None)
                    .order_by("number", "skills__node_id")
                    .values_list("skills__node_id", flat=True)
                )
            )
        if not node_ids:
            node_ids = list(
                KnowledgeNode.objects.filter(
                    assignments__in=assignments
                )
                .order_by("cluster__order", "order", "pk")
                .values_list("pk", flat=True)
                .distinct()
            )
        by_id = {node.pk: node for node in nodes}
        selected = [by_id[node_id] for node_id in node_ids if node_id in by_id]
        now = timezone.now()
        for index, node in enumerate(selected):
            if index < 4:
                mastery = (84, 80, 76, 73)[index]
                peak = mastery
                status = SkillMastery.Status.MASTERED
                practiced = now - timedelta(days=index + 1)
            elif index < 6:
                mastery = (38, 35)[index - 4]
                peak = (79, 76)[index - 4]
                status = SkillMastery.Status.DECAYED
                practiced = now - timedelta(days=13 + index)
            else:
                mastery = 35 + index % 10
                peak = mastery + 3
                status = (
                    SkillMastery.Status.PRACTICED
                    if mastery >= 40
                    else SkillMastery.Status.IN_PROGRESS
                )
                practiced = now - timedelta(days=1 + index % 10)
            SkillMastery.objects.create(
                student=student,
                node=node,
                mastery=mastery,
                peak_mastery=peak,
                peak_at=practiced,
                last_practiced_at=practiced,
                retention_days=7,
                review_count=1 + index % 4,
                status=status,
            )
        return selected

    @staticmethod
    def _plan(student, nodes, trajectory, today):
        plan = StudyPlan.objects.create(
            student=student,
            target_score=80,
            trajectory=trajectory,
            status=StudyPlan.Status.ACTIVE,
        )
        week_start = today - timedelta(days=today.weekday())
        specs = [(today, index) for index in range(4)]
        other_days = [
            week_start + timedelta(days=offset)
            for offset in range(7)
            if week_start + timedelta(days=offset) != today
        ]
        specs.extend((other_days[index % len(other_days)], index + 4) for index in range(10))
        for order, (due, index) in enumerate(specs):
            if due < today or (due == today and index == 0):
                status = StudyPlanItem.Status.DONE
                completed_at = _moment(due, 18)
            elif due == today and index == 1:
                status = StudyPlanItem.Status.IN_PROGRESS
                completed_at = None
            else:
                status = StudyPlanItem.Status.PENDING
                completed_at = None
            StudyPlanItem.objects.create(
                plan=plan,
                node=nodes[index % len(nodes)],
                item_type=(
                    StudyPlanItem.ItemType.REVIEW
                    if index in {2, 7}
                    else StudyPlanItem.ItemType.PRACTICE
                    if index % 3
                    else StudyPlanItem.ItemType.LESSON
                ),
                order=order,
                week_index=0,
                due_date=due,
                status=status,
                completed_at=completed_at,
            )
        return plan

    @classmethod
    def _mock(cls, student, part1, part2, today):
        exam, _ = MockExam.objects.update_or_create(
            title="[Витрина] Пробник",
            is_showcase=True,
            defaults={
                "kind": MockExam.Kind.FULL,
                "duration_minutes": 235,
                "is_active": False,
            },
        )
        mock_part1 = part1[:13]
        reviewed_part2 = part2[:2]
        exam.assignments.set([*mock_part1, *reviewed_part2])
        completed = today - timedelta(days=6)
        snapshot = forecast_snapshot(student)
        result = MockExamResult.objects.create(
            student=student,
            exam=exam,
            status=(
                MockExamResult.Status.PART1_CHECKED
                if reviewed_part2
                else MockExamResult.Status.COMPLETED
            ),
            primary_score=min(11, len(mock_part1)),
            part2_primary_score=0,
            scaled_score=primary_to_scaled(min(11, len(mock_part1))),
            completed_at=_moment(completed, 20),
            forecast_at_start=snapshot,
        )
        MockExamResult.objects.filter(pk=result.pk).update(
            started_at=_moment(completed, 16)
        )
        for index, assignment in enumerate(mock_part1):
            cls._record_attempt(
                student,
                assignment,
                index < 11,
                Attempt.Context.MOCK,
                _moment(completed, 18 + index % 3),
                mock_result=result,
            )

        reviewer, _ = User.objects.get_or_create(
            username="showcase-expert",
            defaults={"role": User.Role.EXPERT, "is_active": False},
        )
        reviewer.role = User.Role.EXPERT
        reviewer.is_active = False
        reviewer.set_unusable_password()
        reviewer.save(update_fields=["role", "is_active", "password"])

        reviews = []
        for index, assignment in enumerate(reviewed_part2):
            reviews.append(
                ExpertReviewRequest.objects.create(
                    student=student,
                    assignment=assignment,
                    mock_result=result,
                    solution_file=f"showcase/solution-{index + 1}.pdf",
                    status=ExpertReviewRequest.Status.SUBMITTED,
                )
            )

        for index, (review, assignment) in enumerate(zip(reviews, reviewed_part2)):
            step = (
                SolutionStep.objects.filter(
                    path__assignment=assignment, path__is_active=True
                )
                .order_by("path__order", "order", "pk")
                .first()
            )
            score = assignment.max_score if index == 0 else max(
                assignment.max_score - 1, 0
            )
            step_marks = []
            if step is not None:
                step_marks.append(
                    {
                        "step_id": step.pk,
                        "outcome": SolutionStepMark.Outcome.DONE,
                        "comment": "Ключевой переход выполнен верно.",
                    }
                )
            finish_review(
                review,
                reviewer,
                {"К1": score},
                comment=(
                    "Полное и аккуратно оформленное решение."
                    if index == 0
                    else "Ход решения верный, потерян один балл за обоснование."
                ),
                related_node_ids=list(
                    assignment.skill_tags.values_list("node_id", flat=True)
                ),
                step_marks=step_marks,
                error_tags=(
                    [MistakeBacklogItem.ErrorType.INCOMPLETE_ARGUMENT]
                    if score < assignment.max_score
                    else None
                ),
            )
        reviewed_at = _moment(completed + timedelta(days=1), 18)
        for review in reviews:
            review.refresh_from_db()
            ExpertReviewRequest.objects.filter(pk=review.pk).update(
                created_at=_moment(completed, 20),
                reviewed_at=reviewed_at,
            )
            Attempt.objects.filter(pk=review.attempt_id).update(created_at=reviewed_at)
            event_id = Event.objects.filter(
                student=student,
                event_type=Event.Type.ATTEMPT_SUBMITTED,
                payload__assignment_id=review.assignment_id,
            ).order_by("-pk").values_list("pk", flat=True).first()
            if event_id is not None:
                Event.objects.filter(pk=event_id).update(created_at=reviewed_at)
        result.refresh_from_db()
        return result

    @staticmethod
    def _backlog(student, assignments, today):
        candidates = []
        for assignment in assignments:
            tag = assignment.skill_tags.select_related("node").first()
            if tag is not None:
                candidates.append((assignment, tag.node))
        existing = list(
            MistakeBacklogItem.objects.filter(
                student=student,
                status__in=MistakeBacklogItem.active_statuses(),
            )
        )
        index = 0
        while len(existing) < 7 and index < len(candidates):
            assignment, node = candidates[index]
            index += 1
            item, _ = MistakeBacklogItem.objects.get_or_create(
                student=student,
                assignment=assignment,
                node=node,
                defaults={
                    "status": MistakeBacklogItem.Status.IN_REVIEW,
                    "error_count": 1 + index % 3,
                    "error_type": (
                        MistakeBacklogItem.ErrorType.ARITHMETIC_SLIP
                        if index % 2
                        else MistakeBacklogItem.ErrorType.MISREAD_CONDITION
                    ),
                },
            )
            if item not in existing:
                existing.append(item)
        for index, item in enumerate(existing[:7]):
            item.reviews.all().delete()
            for interval, due in ((1, today), (3, today + timedelta(days=3)), (7, today + timedelta(days=7))):
                ReviewSchedule.objects.create(
                    backlog_item=item,
                    interval_days=interval,
                    due_date=due,
                )

    @staticmethod
    def _gamification(student, today):
        attempts = Attempt.objects.filter(student=student)
        earned_xp = sum(
            10 if value is True else 2
            for value in attempts.values_list("is_correct", flat=True)
        )
        profile, _ = GamificationProfile.objects.get_or_create(student=student)
        if profile.xp < earned_xp:
            award_xp(
                student,
                earned_xp - profile.xp,
                source="showcase_history",
                attempt_count=attempts.count(),
            )
            profile.refresh_from_db()
        profile.level = level_for_xp(profile.xp)
        profile.streak_current = 12
        profile.streak_best = 14
        profile.streak_period_anchor = today
        profile.streak_freezes = max(profile.streak_freezes, 1)
        profile.leagues_enabled = True
        profile.league = League.GAMMA
        profile.save()
        quests = generate_weekly_quests(student, today)
        week_start = today - timedelta(days=today.weekday())
        attempts_this_week = attempts.filter(
            created_at__date__gte=week_start, created_at__date__lte=today
        ).count()
        for quest in quests:
            quest.progress_count = min(
                quest.target_count,
                attempts_this_week if quest.quest_type == WeeklyQuest.QuestType.SOLVE_TASKS else 5,
            )
            quest.completed = quest.progress_count >= quest.target_count
            quest.save(update_fields=["progress_count", "completed"])
        return profile

    @staticmethod
    def _economy(student):
        purchased = []
        for slot in (ShopItem.Slot.AVATAR, ShopItem.Slot.FRAME, ShopItem.Slot.THEME):
            item = (
                ShopItem.objects.filter(
                    is_active=True,
                    slot=slot,
                    tier=ShopItem.Tier.PAID,
                    effect=ShopItem.Effect.NONE,
                )
                .order_by("price_coins", "pk")
                .first()
            )
            if item is not None and student.wallet.balance >= item.price_coins:
                purchased_item = purchase(student, item)
                if purchased_item is not None:
                    purchased.append(item)
        for item in purchased:
            equip(student, item)

    @staticmethod
    def _arena(student, today):
        ArenaProfile.objects.create(
            student=student, rating=1120, matches_played=2, wins=2
        )
        for index, mode in enumerate((Match.Mode.SPEED, Match.Mode.QUIZ)):
            finished = _moment(today - timedelta(days=index + 2), 20)
            match = Match.objects.create(
                mode=mode,
                status=Match.Status.FINISHED,
                created_by=student,
                bot_level=2 + index,
                started_at=finished - timedelta(minutes=4),
                finished_at=finished,
            )
            MatchParticipant.objects.create(
                match=match,
                student=student,
                score=700 - index * 100,
                correct_count=7 - index,
                total_time_ms=145000,
                joined_at=match.started_at,
                started_at=match.started_at,
                finished_at=finished,
            )
            MatchParticipant.objects.create(
                match=match,
                is_bot=True,
                score=500,
                correct_count=5,
                total_time_ms=160000,
                joined_at=match.started_at,
                started_at=match.started_at,
                finished_at=finished,
            )

    @staticmethod
    def _league(student, today):
        starts, ends = season_bounds(today)
        season, _ = LeagueSeason.objects.get_or_create(
            starts_on=starts,
            defaults={"ends_on": ends, "status": LeagueSeason.Status.ACTIVE},
        )
        cohort, _ = LeagueCohort.objects.get_or_create(
            season=season, league=League.GAMMA, index=SHOWCASE_COHORT_INDEX
        )
        LeagueMember.objects.create(
            cohort=cohort,
            student=student,
            xp=student.gamification_profile.xp,
        )
        fill_cohort(cohort)

    @staticmethod
    def _snapshots_and_report(student, today):
        ProgressSnapshot.objects.filter(student=student).delete()
        current = forecast_interval(student)["scaled"]
        history = ((18, 52), (12, 58), (6, 64), (0, current))
        for days_ago, score in history:
            snapshot = ProgressSnapshot.objects.create(
                student=student,
                start_score=52,
                predicted_score=score,
                target_score=80,
                average_mastery=42 + (18 - days_ago) * 1.2,
                weak_topics=[],
            )
            ProgressSnapshot.objects.filter(pk=snapshot.pk).update(
                created_at=_moment(today - timedelta(days=days_ago), 22)
            )
        ParentReport.objects.filter(student=student).delete()
        from apps.progress.services import build_parent_report

        build_parent_report(student)
