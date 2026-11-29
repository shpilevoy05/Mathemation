"""Text conspect as HTML: paragraphs and lists instead of raw line breaks.

Conspect bodies are plain text written by the methodist team: paragraphs are
separated by a blank line, list items start with «- » or «1. », and formulas
are LaTeX in ``\\( … \\)`` (KaTeX renders them in the browser). Source lines are
wrapped at ~80 characters, so lines inside a paragraph are joined.
"""

import re

from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()

_BULLET = re.compile(r"^\s*[-•*]\s+")
_NUMBER = re.compile(r"^\s*\d+[.)]\s+")


def _list_kind(line: str) -> str | None:
    if _BULLET.match(line):
        return "ul"
    if _NUMBER.match(line):
        return "ol"
    return None


def _render_paragraph(lines: list[str]) -> str:
    html = []
    kind = None
    items: list[list[str]] = []
    text: list[str] = []

    def flush_text():
        if text:
            html.append("<p>" + escape(" ".join(text)) + "</p>")
            text.clear()

    def flush_list():
        nonlocal kind
        if items:
            body = "".join("<li>" + escape(" ".join(item)) + "</li>" for item in items)
            html.append(f"<{kind}>{body}</{kind}>")
            items.clear()
        kind = None

    for raw in lines:
        line = raw.strip()
        item_kind = _list_kind(raw)
        if item_kind:
            flush_text()
            if kind and kind != item_kind:
                flush_list()
            kind = item_kind
            marker = _BULLET if item_kind == "ul" else _NUMBER
            items.append([marker.sub("", raw, count=1).strip()])
        elif items and raw[:1].isspace():
            items[-1].append(line)  # wrapped continuation of a list item
        else:
            flush_list()
            text.append(line)
    flush_text()
    flush_list()
    return "".join(html)


@register.filter
def conspect_html(value: str) -> str:
    """Render a conspect body as escaped paragraphs and lists."""
    if not value:
        return ""
    paragraphs = re.split(r"\n\s*\n", value.strip())
    return mark_safe("".join(_render_paragraph(p.splitlines()) for p in paragraphs if p.strip()))
