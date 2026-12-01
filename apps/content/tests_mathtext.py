"""LaTeX in task statements: data integrity, KaTeX parsing and plain-text fallback."""

import json
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import SimpleTestCase

from .approved_wbs import approved_items
from .mathtext import latex_to_plain

FORMULA = re.compile(r"\\\((.*?)\\\)")


def statement_formulas():
    for item in approved_items():
        for index, match in enumerate(FORMULA.finditer(item["statement"])):
            yield f"{item['wbs_id']}#{index}", match.group(1)


class StatementLatexIntegrityTests(SimpleTestCase):
    def test_delimiters_are_balanced_and_not_nested(self):
        problems = []
        for item in approved_items():
            text = item["statement"]
            rest = FORMULA.sub("", text)
            if any(token in rest for token in ("\\(", "\\)")):
                problems.append(item["wbs_id"])
            if any("\\(" in formula for formula in FORMULA.findall(text)):
                problems.append(item["wbs_id"])
            # Only \( … \) is used in the bank; «$» would be a second, unrendered syntax.
            if "$" in text or "\\[" in text:
                problems.append(item["wbs_id"])
        self.assertEqual(problems, [])

    def test_bank_statements_use_latex(self):
        with_formulas = [item for item in approved_items() if FORMULA.search(item["statement"])]
        self.assertGreater(len(with_formulas), 300)
        statement = next(i["statement"] for i in approved_items() if i["wbs_id"] == "TASK-N8-017")
        self.assertEqual(statement, r"Найдите значение выражения \(\dfrac{(7\sqrt{3})^{2}}{5}\).")

    def test_no_plain_unicode_math_left_in_text_outside_formulas(self):
        """Roots, powers and fractions belong inside formulas; units like «см³» may stay."""
        leftovers = []
        for item in approved_items():
            outside = FORMULA.sub(" ", item["statement"])
            if re.search(r"√|∛|∜|\d\s*/\s*\d|\^", outside):
                leftovers.append((item["wbs_id"], outside))
        self.assertEqual(leftovers, [])

    def test_every_formula_parses_in_vendored_katex(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        katex = Path(settings.BASE_DIR) / "static" / "vendor" / "katex" / "katex.min.js"
        helper = Path(__file__).parent / "test_support" / "katex_render.cjs"
        formulas = [{"id": key, "tex": tex} for key, tex in statement_formulas()]
        self.assertGreater(len(formulas), 800)
        with TemporaryDirectory() as folder:
            data = Path(folder) / "formulas.json"
            data.write_text(json.dumps(formulas, ensure_ascii=False), encoding="utf-8")
            result = subprocess.run(
                [node, str(helper), str(katex), str(data)],
                capture_output=True, text=True, encoding="utf-8", timeout=120,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class LatexToPlainTests(SimpleTestCase):
    def test_text_without_formulas_is_unchanged(self):
        text = "Монету бросают дважды. Ответ дайте в градусах."
        self.assertEqual(latex_to_plain(text), text)

    def test_real_bank_patterns(self):
        cases = {
            r"Найдите значение выражения \(\dfrac{(7\sqrt{3})^{2}}{5}\).":
                "Найдите значение выражения (7√3)²/5.",
            r"Решите уравнение \(\dfrac{x-63}{x-3}=-5\).":
                "Решите уравнение (x−63)/(x−3)=−5.",
            r"Решите уравнение \(\left(\dfrac{1}{2}\right)^{4x-16}=\dfrac{1}{16}\).":
                "Решите уравнение (1/2)^(4x−16)=1/16.",
            r"Решите уравнение \(-\left(\dfrac{3}{4}\right)x=-1\tfrac{1}{2}\).":
                "Решите уравнение −(3/4)x=−1 1/2.",
            r"Решите уравнение \(\log_{\frac{1}{3}}(9-3x)=-2\).":
                "Решите уравнение log_(1/3)(9−3x)=−2.",
            r"Найдите \(\operatorname{tg} A\), если \(AC=2\sqrt{6}\).":
                "Найдите tg A, если AC=2√6.",
            r"Найдите \(\sqrt[5]{9}\cdot \sqrt[3]{x}\).":
                "Найдите ⁵√9·∛x.",
            r"Решите уравнение \(3^{3+4x}=0{,}36\cdot 5^{3+4x}\).":
                "Решите уравнение 3^(3+4x)=0,36·5^(3+4x).",
            r"Известно, что \(\angle ABC=52^\circ\).":
                "Известно, что ∠ABC=52°.",
            r"где \(f=600\,000\) тыс. руб.":
                "где f=600 000 тыс. руб.",
            r"на уровне \(T_{\text{п}}=15\) °С":
                "на уровне Tп=15 °С",
            r"Вектор \(\vec{c}\) равен \(0{,}5\vec{b}-\vec{a}\), \(\overrightarrow{AB}\).":
                "Вектор c⃗ равен 0,5b⃗−a⃗, AB.",
            r"закон \(pV^{1{,}4}=\text{const}\)":
                "закон pV^(1,4)=const",
            r"\(\log_{0{,}25} 16+\log_{2} 4\)":
                "log_(0,25) 16+log₂ 4",
        }
        for latex, plain in cases.items():
            with self.subTest(latex=latex):
                self.assertEqual(latex_to_plain(latex), plain)

    def test_display_formula(self):
        self.assertEqual(latex_to_plain(r"Решите: \[x^{2}=4\]"), "Решите: x²=4")

    def test_every_bank_statement_becomes_plain_text(self):
        for item in approved_items():
            plain = latex_to_plain(item["statement"])
            with self.subTest(item=item["wbs_id"]):
                self.assertNotRegex(plain, r"[\\{}]")
