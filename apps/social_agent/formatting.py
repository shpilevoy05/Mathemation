from __future__ import annotations

import html
import re


_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_ITALIC = re.compile(r"(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)")


def _format_line(line: str) -> str:
    candidates = [
        (match.start(), match.end(), "b", match.group(1))
        for match in _BOLD.finditer(line)
    ]
    candidates.extend(
        (match.start(), match.end(), "i", match.group(1))
        for match in _ITALIC.finditer(line)
    )
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))

    selected = []
    cursor = 0
    for candidate in candidates:
        if candidate[0] >= cursor:
            selected.append(candidate)
            cursor = candidate[1]

    rendered = []
    cursor = 0
    for start, end, tag, content in selected:
        rendered.append(html.escape(line[cursor:start]))
        rendered.append(f"<{tag}>{html.escape(content)}</{tag}>")
        cursor = end
    rendered.append(html.escape(line[cursor:]))
    return "".join(rendered)


def to_telegram_html(text: str) -> str:
    """Escape text and render the supported single-line Telegram markup."""

    return "".join(_format_line(line) for line in text.splitlines(keepends=True))
