from django.test import TestCase
from django.utils import timezone

from apps.social_agent.models import BrandProfile, Channel, Post, Rubric
from apps.social_agent.services import _prompt
from apps.social_agent.sources import SourceMaterial


class PromptTests(TestCase):
    def make_post(self):
        channel = Channel.objects.create(platform="telegram", title="Канал", external_id="@test")
        rubric = Rubric.objects.create(
            slug="prompt",
            title="Совет",
            audience="students",
            source_kind="evergreen",
            prompt_hint="Коротко и по делу",
        )
        return Post.objects.create(channel=channel, rubric=rubric, scheduled_for=timezone.now())

    def test_samples_are_framed_as_style_only_and_source_context_is_kept(self):
        BrandProfile.objects.create(
            name="Матемация",
            tone_of_voice="Спокойный тон",
            good_post_examples="Пример с [проверенным фактом]",
        )
        material = SourceMaterial(
            facts={"topic": "Производная"},
            reference_text="Проверенный исходный материал",
            source_ref="test",
        )

        messages = _prompt(self.make_post(), material, failed_details="length: слишком длинно")
        system = messages[0]["content"]
        instruction = messages[1]["content"]

        self.assertIn("Не выводи текст в квадратных скобках", system)
        self.assertIn("Тон голоса и правила подачи:\nСпокойный тон", instruction)
        self.assertIn("Образцы стиля (подражай построению, ритму и оформлению", instruction)
        self.assertIn("НЕ переноси из них факты, числа, темы, условия задач и обещания", instruction)
        self.assertIn("сами скобки в пост не выводи", instruction)
        self.assertIn("Оформление: только **жирный** и _курсив_", instruction)
        self.assertIn("Проверенные факты: {'topic': 'Производная'}", instruction)
        self.assertIn("Исправь нарушения предыдущей версии:\nlength: слишком длинно", instruction)
        self.assertIn("<safe-draft>\nПроверенный исходный материал\n</safe-draft>", instruction)

    def test_empty_tone_and_samples_sections_are_omitted(self):
        BrandProfile.objects.create(name="Матемация", tone_of_voice="  ", good_post_examples="")
        material = SourceMaterial(facts={}, reference_text="Материал", source_ref="test")

        instruction = _prompt(self.make_post(), material)[1]["content"]

        self.assertNotIn("Тон голоса и правила подачи:", instruction)
        self.assertNotIn("Образцы стиля", instruction)
        self.assertIn("Проверенные факты: {}", instruction)
        self.assertIn("<safe-draft>\nМатериал\n</safe-draft>", instruction)
