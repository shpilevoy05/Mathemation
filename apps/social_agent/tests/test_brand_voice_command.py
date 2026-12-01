from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.social_agent.checks import banned_phrase
from apps.social_agent.management.commands.load_brand_voice import parse_sections
from apps.social_agent.models import BrandProfile


BRAND_VOICE_PATH = Path(settings.BASE_DIR) / "docs" / "social" / "brand-voice.md"


class LoadBrandVoiceTests(TestCase):
    def test_real_document_creates_profile_and_keeps_sample_headings(self):
        call_command("load_brand_voice", stdout=StringIO())

        profile = BrandProfile.objects.get()
        sections = parse_sections(BRAND_VOICE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(profile.name, "Матемация")
        self.assertEqual(profile.tone_of_voice, sections["Тон голоса"])
        self.assertEqual(profile.good_post_examples, sections["Образцы постов"])
        self.assertTrue(profile.good_post_examples.startswith("Образцы показывают"))
        self.assertIn("### Задача дня", profile.good_post_examples)

    def test_merges_phrases_preserves_other_fields_and_is_idempotent(self):
        profile = BrandProfile.objects.create(
            name="Существующее имя",
            description="Не менять",
            signature="Подпись",
            hashtags=["математика"],
            forbidden_phrases=["ДЁШЕВ", "свой запрет", "дешев"],
        )

        first_output = StringIO()
        call_command("load_brand_voice", stdout=first_output)
        profile.refresh_from_db()

        self.assertEqual(profile.name, "Существующее имя")
        self.assertEqual(profile.description, "Не менять")
        self.assertEqual(profile.signature, "Подпись")
        self.assertEqual(profile.hashtags, ["математика"])
        self.assertEqual(profile.forbidden_phrases[:2], ["ДЁШЕВ", "свой запрет"])
        self.assertEqual(
            sum(phrase.casefold().replace("ё", "е") == "дешев" for phrase in profile.forbidden_phrases),
            1,
        )
        self.assertIn("forbidden_phrases: добавлено", first_output.getvalue())
        self.assertIn("удалено дублей 1", first_output.getvalue())

        second_output = StringIO()
        call_command("load_brand_voice", stdout=second_output)
        self.assertIn("Изменений нет.", second_output.getvalue())

    def test_dry_run_writes_nothing(self):
        output = StringIO()

        call_command("load_brand_voice", "--dry-run", stdout=output)

        self.assertFalse(BrandProfile.objects.exists())
        self.assertIn("Сухой прогон: ничего не изменено.", output.getvalue())

    def test_missing_section_raises_command_error_naming_it(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "voice.md"
            path.write_text(
                "## Тон голоса\nТон\n\n## Образцы постов\nОбразец\n",
                encoding="utf-8",
            )

            with self.assertRaisesMessage(CommandError, "## Запретные формулировки"):
                call_command("load_brand_voice", "--path", str(path), stdout=StringIO())

    def test_every_real_sample_passes_banned_phrase_check(self):
        sections = parse_sections(BRAND_VOICE_PATH.read_text(encoding="utf-8"))
        forbidden = [
            line[2:].strip()
            for line in sections["Запретные формулировки"].splitlines()
            if line.startswith("- ")
        ]
        profile = BrandProfile(name="Матемация", forbidden_phrases=forbidden)
        samples = sections["Образцы постов"].split("\n### ")[1:]

        self.assertTrue(samples)
        failures = []
        for sample in samples:
            heading, body = sample.split("\n", 1)
            result = banned_phrase(body.strip(), profile)
            if not result.passed:
                failures.append(f"{heading}: {result.detail}")
        self.assertEqual(failures, [], "Образцы с запретными фразами: " + "; ".join(failures))
