"""Small language helpers shared across product apps."""


def ru_plural(number: int, one: str, few: str, many: str) -> str:
    """Choose a Russian noun form for an integer."""
    value = abs(int(number)) % 100
    if 11 <= value <= 14:
        return many
    tail = value % 10
    if tail == 1:
        return one
    if 2 <= tail <= 4:
        return few
    return many
