"""The mentor works with plain school notation even though statements store LaTeX."""

import json

from django.test import TestCase, override_settings

from apps.knowledge.tests import make_node, make_student
from apps.practice.models import Attempt
from apps.practice.tests import make_assignment

from .models import AiHintSession
from .providers import LLMHintProvider
from .services import GUARDRAIL_BLOCK_TEXT, request_hint

LATEX_STATEMENT = r"Решите уравнение \(3^{3+4x}=0{,}36\cdot 5^{3+4x}\)."


class StatementCoefficientProvider:
    def generate_hint(self, assignment, question: str, hint_number: int) -> str:
        return "Раздели обе части на 5 в той же степени и сравни с коэффициентом 0,36 из условия."


class MentorLatexStatementTests(TestCase):
    def setUp(self):
        self.student = make_student()
        self.node = make_node()
        self.assignment = make_assignment(self.node, answer="0,36")
        self.assignment.statement = LATEX_STATEMENT
        self.assignment.reference_solution = "Перейди к основанию 3/5."
        self.assignment.save(update_fields=["statement", "reference_solution"])

    @override_settings(
        AI_MENTOR_LLM_FORMAT="openai",
        AI_MENTOR_LLM_BASE_URL="https://llm.example/v1/chat/completions",
        AI_MENTOR_LLM_API_KEY="test-key",
        AI_MENTOR_LLM_MODEL="test-model",
    )
    def test_llm_receives_the_statement_in_plain_notation(self):
        # The privacy layer masks the answer value in the prompt; use one that the
        # statement does not contain so the whole statement stays visible.
        self.assignment.correct_answer = "-2"
        self.assignment.save(update_fields=["correct_answer"])
        captured = {}

        def transport(url, headers, payload):
            captured.update(payload=payload)
            return {"choices": [{"message": {"content": "С какого основания начнёшь?"}}]}

        session = AiHintSession.objects.create(
            student=self.student, assignment=self.assignment, node=self.node
        )
        LLMHintProvider(transport=transport).generate_hint(
            self.assignment, "Помоги", 1, session=session
        )

        serialized = json.dumps(captured["payload"], ensure_ascii=False)
        self.assertIn("3^(3+4x)=0,36·5^(3+4x)", serialized)
        self.assertNotIn("dfrac", serialized)
        self.assertNotIn("{,}", serialized)

    @override_settings(AI_MENTOR_PROVIDER="apps.ai_mentor.tests_latex.StatementCoefficientProvider")
    def test_number_from_a_latex_statement_is_not_taken_for_the_answer(self):
        result = request_hint(self.student, self.assignment, "Подскажи", Attempt.Context.LESSON)

        self.assertNotEqual(result["text"], GUARDRAIL_BLOCK_TEXT)
        self.assertIn("0,36", result["text"])
