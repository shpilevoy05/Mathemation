from __future__ import annotations

import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ...models import BrandProfile


SECTION_NAMES = ("Тон голоса", "Образцы постов", "Запретные формулировки")


def parse_sections(text: str) -> dict[str, str]:
    lines = text.splitlines(keepends=True)
    headings = {
        line.rstrip("\r\n")[3:]: index
        for index, line in enumerate(lines)
        if line.startswith("## ")
    }
    sections = {}
    for name in SECTION_NAMES:
        if name not in headings:
            raise CommandError(f"Отсутствует раздел: ## {name}")
        start = headings[name] + 1
        end = next(
            (index for index in range(start, len(lines)) if lines[index].startswith("## ")),
            len(lines),
        )
        sections[name] = "".join(lines[start:end]).strip()
    return sections


def _normalise_phrase(value: str) -> str:
    return value.casefold().replace("ё", "е")


def _forbidden_phrases(section: str) -> list[str]:
    return [match.group(1).strip() for match in re.finditer(r"(?m)^- (.+)$", section)]


class Command(BaseCommand):
    help = "Загрузить голос бренда и образцы постов из Markdown-файла."

    def add_arguments(self, parser):
        parser.add_argument(
            "--path",
            default="docs/social/brand-voice.md",
            help="Путь к Markdown-файлу, относительно корня проекта или абсолютный.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Показать изменения и ничего не сохранять.",
        )

    def handle(self, *args, **options):
        path = Path(options["path"])
        if not path.is_absolute():
            path = Path(settings.BASE_DIR) / path
        try:
            sections = parse_sections(path.read_text(encoding="utf-8"))
        except OSError as error:
            raise CommandError(f"Не удалось прочитать файл {path}: {error}") from error

        profile = BrandProfile.objects.first()
        is_new = profile is None
        if profile is None:
            profile = BrandProfile(name="Матемация")

        tone = sections["Тон голоса"]
        examples = sections["Образцы постов"]
        existing_phrases = profile.forbidden_phrases if isinstance(profile.forbidden_phrases, list) else []
        phrases = []
        known = set()
        removed_duplicates = 0
        for phrase in existing_phrases:
            if isinstance(phrase, str):
                normalised = _normalise_phrase(phrase)
                if normalised in known:
                    removed_duplicates += 1
                    continue
                known.add(normalised)
            phrases.append(phrase)
        added = []
        for phrase in _forbidden_phrases(sections["Запретные формулировки"]):
            normalised = _normalise_phrase(phrase)
            if normalised not in known:
                phrases.append(phrase)
                added.append(phrase)
                known.add(normalised)

        changes = []
        if profile.tone_of_voice != tone:
            changes.append(f"tone_of_voice: {len(profile.tone_of_voice)} → {len(tone)} символов")
        if profile.good_post_examples != examples:
            changes.append(
                f"good_post_examples: {len(profile.good_post_examples)} → {len(examples)} символов"
            )
        if phrases != existing_phrases:
            phrase_change = f"forbidden_phrases: добавлено {len(added)}"
            if added:
                phrase_change += f" ({', '.join(added)})"
            if removed_duplicates:
                phrase_change += f"; удалено дублей {removed_duplicates}"
            changes.append(phrase_change)

        if changes:
            for line in changes:
                self.stdout.write(line)
        else:
            self.stdout.write("Изменений нет.")

        if options["dry_run"]:
            self.stdout.write("Сухой прогон: ничего не изменено.")
            return

        if changes or is_new:
            profile.tone_of_voice = tone
            profile.good_post_examples = examples
            profile.forbidden_phrases = phrases
            profile.save()
