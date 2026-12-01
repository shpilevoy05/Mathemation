"""Переход от августовского проекта к утверждённому формату ФИПИ."""

from .numbering import EGE_2027_RENUMBERING

APPROVED_NUMBER = {draft: original for original, draft in EGE_2027_RENUMBERING.items()}
# Содержательная разметка навыков для вернувшегося задания №12.
# Коды подтверждены мастер-картой v0.2 от 25.11.2026. Новые узлы №12
# отсутствуют в августовской нумерации, поэтому номер добавляется после её
# перевода, а не пропускается через APPROVED_NUMBER.
TASK_12_SKILLS = {
    "SK-MA-0001", "SK-MA-0010", "SK-MA-0025", "SK-MA-0029", "SK-MA-0031",
    "SK-MA-0051", "SK-MA-0053", "SK-MA-0056", "SK-MA-0062", "SK-MA-0064",
    "SK-MA-0066", "SK-MA-0067", "SK-MA-0071", "SK-MA-0081", "SK-MA-0085",
    "SK-MA-0086", "SK-MA-0092", "SK-MA-0149", "SK-MA-0150", "SK-MA-0151",
    "SK-MA-0154", "SK-MA-0277", "SK-MA-0278", "SK-MA-0279", "SK-MA-0280",
    "SK-MA-0281", "SK-MA-0282", "SK-MA-0283", "SK-MA-0284", "SK-MA-0285",
    "SK-MA-0286", "SK-MA-0287", "SK-MA-0288", "SK-MA-0289",
}
DRAFT_ONLY_NODES = {"random-variables", "personal-finance"}


def approved_skill_numbers(code, draft_numbers):
    if code in DRAFT_ONLY_NODES:
        return []
    numbers = {APPROVED_NUMBER[number] for number in draft_numbers if number in APPROVED_NUMBER}
    if code in TASK_12_SKILLS:
        numbers.add(12)
    return sorted(numbers)
