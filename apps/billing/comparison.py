"""Что входит в каждый тариф — таблица сравнения на странице «Тарифы».

Источник правды для витрины, по образцу сравнительных таблиц онлайн-школ:
строка — возможность, ячейка — есть (True), нет (False) или условие (строка).
Ключ ячейки — код тарифа (Tariff.code); тариф с новым кодом получит прочерки,
пока его не добавят сюда.

Важно: доступ ученика по тарифу решает apps/billing/access.py по флагам в
Tariff.features, а не эта таблица. Перед включением оплаты (BILLING_ENFORCED=1)
флаги должны совпадать с таблицей — см. docs/launch-plan.md §2.2.

ДОПУЩЕНИЯ, которые владелец подтверждает (2026-12-01):
- «Интенсив» включает всё из «С проверкой эксперта»;
- лимит подсказок наставника одинаков во всех тарифах.
"""

from __future__ import annotations

YES, NO = True, False

COMPARISON: list[dict] = [
    {"group": "Учёба", "rows": [
        ("Входная диагностика и карта навыков", {"solo": YES, "expert": YES, "intensive": YES}),
        ("Личный план под ваши часы", {"solo": YES, "expert": YES, "intensive": YES}),
        ("Уроки, конспекты и видеоразборы", {"solo": YES, "expert": YES, "intensive": YES}),
        ("Задачи с автоматической проверкой", {"solo": YES, "expert": YES, "intensive": YES}),
        ("Повторение ошибок по расписанию", {"solo": YES, "expert": YES, "intensive": YES}),
        ("Пробные экзамены", {"solo": YES, "expert": YES, "intensive": "каждую неделю"}),
    ]},
    {"group": "Поддержка", "rows": [
        ("Подсказки ИИ-наставника", {"solo": "до 30 в месяц", "expert": "до 30 в месяц", "intensive": "до 30 в месяц"}),
        ("Проверка второй части экспертом", {"solo": NO, "expert": "до 20 работ в месяц, за 24 часа", "intensive": "до 20 работ в месяц, за 24 часа"}),
        ("Разбор с куратором", {"solo": NO, "expert": NO, "intensive": "2 раза в месяц"}),
    ]},
    {"group": "Результат", "rows": [
        ("Прогноз балла при текущем темпе", {"solo": YES, "expert": YES, "intensive": YES}),
        ("Еженедельный отчёт родителю", {"solo": YES, "expert": YES, "intensive": YES}),
        ("Арена и лиги", {"solo": YES, "expert": YES, "intensive": YES}),
    ]},
]


def comparison_table(tariffs) -> list[dict]:
    """Строки для шаблона в порядке колонок `tariffs`; неизвестный тариф — прочерк."""
    codes = [tariff.code for tariff in tariffs]
    table = []
    for section in COMPARISON:
        rows = []
        for label, cells in section["rows"]:
            rows.append({
                "label": label,
                "cells": [_cell(cells.get(code)) for code in codes],
            })
        table.append({"group": section["group"], "rows": rows})
    return table


def _cell(value) -> dict:
    if value is True:
        return {"kind": "yes", "text": "есть"}
    if value is False or value is None:
        return {"kind": "no", "text": "нет"}
    return {"kind": "text", "text": str(value)}
