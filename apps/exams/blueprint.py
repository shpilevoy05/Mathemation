"""Загрузка утверждённой структуры ЕГЭ по профильной математике."""

from django.db import transaction

from .format_2027 import MAX_PRIMARY_SCORE, PRIMARY_TO_SCALED, SCALE_IS_OFFICIAL, TASKS, TITLE, YEAR


@transaction.atomic
def load_blueprint(*, dry_run: bool = False, activate: bool = True) -> dict:
    """Разложить структуру экзамена по базе. Идемпотентно.

    Задания привязываются к тем узлам графа, у которых номер задания указан
    в `ege_task_numbers`: связь описывает методист в разметке навыков, а не
    этот файл. Незамапленное задание остаётся без навыков — это видно в отчёте
    и означает, что графу нечего сказать про целый номер экзамена.
    """
    from apps.knowledge.models import KnowledgeNode

    from .models import ExamProfile, ExamTask, ExamTaskSkill

    if len(PRIMARY_TO_SCALED) != MAX_PRIMARY_SCORE + 1:
        raise ValueError(
            f"Шкала перевода описывает {len(PRIMARY_TO_SCALED)} значений, "
            f"а первичных баллов {MAX_PRIMARY_SCORE + 1}."
        )

    nodes = list(KnowledgeNode.objects.only("id", "ege_task_numbers"))
    by_number: dict[int, list[int]] = {}
    for node in nodes:
        for number in node.ege_task_numbers or []:
            by_number.setdefault(int(number), []).append(node.pk)

    report = {
        "year": YEAR,
        "tasks": len(TASKS),
        "max_primary_score": MAX_PRIMARY_SCORE,
        "created": False,
        "linked": 0,
        "tasks_without_skills": [
            number for number, _part, _score, _difficulty, _title in TASKS
            if not by_number.get(number)
        ],
        "dry_run": dry_run,
    }
    if dry_run:
        return report

    if activate:
        ExamProfile.objects.exclude(year=YEAR).filter(is_active=True).update(is_active=False)

    profile, created = ExamProfile.objects.update_or_create(
        year=YEAR,
        defaults={
            "title": TITLE,
            "max_primary_score": MAX_PRIMARY_SCORE,
            "primary_to_scaled": list(PRIMARY_TO_SCALED),
            "scale_is_official": SCALE_IS_OFFICIAL,
            **({"is_active": True} if activate else {}),
        },
    )
    report["created"] = created

    numbers = {number for number, *_rest in TASKS}
    for number, part, max_score, difficulty, title in TASKS:
        task, _ = ExamTask.objects.update_or_create(
            profile=profile, number=number,
            defaults={
                "exam_part": part,
                "max_score": max_score,
                "difficulty": difficulty,
                "title": title,
            },
        )
        wanted = set(by_number.get(number, []))
        ExamTaskSkill.objects.filter(task=task).exclude(node_id__in=wanted).delete()
        for node_id in wanted:
            _, made = ExamTaskSkill.objects.get_or_create(task=task, node_id=node_id)
            report["linked"] += int(made)
    # Задания, которых больше нет в структуре, из профиля убираем: иначе сумма
    # баллов профиля перестанет совпадать с максимальным первичным баллом.
    profile.tasks.exclude(number__in=numbers).delete()
    return report
