"""Task text with LaTeX formulas: back to readable Unicode for non-HTML uses.

Statements store formulas as KaTeX-delimited LaTeX: ``\\( … \\)`` inline and
``\\[ … \\]`` on a separate line. The browser renders them. Everything that
leaves the HTML page — Telegram posts, the AI mentor prompt, the guardrail
that compares numbers with the statement — needs plain school notation
instead: ``\\dfrac{x-63}{x-3}`` becomes ``(x−63)/(x−3)``.
"""

from __future__ import annotations

import re

_FORMULA = re.compile(r"\\\((.*?)\\\)|\\\[(.*?)\\\]", re.DOTALL)

_SYMBOLS = {
    "cdot": "·", "times": "×", "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥",
    "ne": "≠", "neq": "≠", "pi": "π", "circ": "°", "angle": "∠", "infty": "∞",
    "pm": "±", "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ",
    "Delta": "Δ", "varepsilon": "ε", "eta": "η", "lambda": "λ", "mu": "μ",
    "nu": "ν", "rho": "ρ", "sigma": "σ", "varphi": "φ", "omega": "ω", "tau": "τ",
    "sin": "sin", "cos": "cos", "log": "log", "ln": "ln", "lg": "lg",
    "in": "∈", "cup": "∪", "cap": "∩",
}
_SPACES = {",": " ", ";": " ", ":": " ", "!": "", " ": " ", "quad": " ", "qquad": " "}
_DROP = {"left", "right", "displaystyle", "textstyle"}
_SUPERSCRIPT = str.maketrans("0123456789+-−=()nix", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿⁱˣ")
_SUBSCRIPT = str.maketrans("0123456789+-−=()aeoxnpkmt", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₐₑₒₓₙₚₖₘₜ")
_ATOM = re.compile(r"[\w.,'π√∛∜⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉°]+")


def latex_to_plain(text: str) -> str:
    """Replace every delimited formula in ``text`` with plain Unicode."""
    if not text or "\\" not in text:
        return text
    return _FORMULA.sub(lambda m: _Renderer(m.group(1) if m.group(1) is not None else m.group(2)).render(), text)


def _wrapped(value: str) -> bool:
    """``(…)`` whose opening bracket closes at the very end (maybe with a power)."""
    if not value.startswith("("):
        return False
    depth = 0
    for index, char in enumerate(value):
        depth += char == "("
        depth -= char == ")"
        if depth == 0:
            rest = value[index + 1:]
            return all(c in "⁰¹²³⁴⁵⁶⁷⁸⁹⁻" for c in rest)
    return False


def _group(value: str) -> str:
    value = value.strip()
    if _ATOM.fullmatch(value) or _wrapped(value):
        return value
    return f"({value})"


def _script(value: str, table: dict, mark: str) -> str:
    """``x²`` and ``A₁`` when Unicode has every character, else ``^(…)``/``_(…)``."""
    value = value.strip()
    # Only plain numbers become ² or ₁₂: «⁴ˣ⁻¹⁶» is unreadable and the mentor
    # guardrail parses «^(4x−16)», not superscript letters.
    if value.isdigit():
        return value.translate(table)
    if mark == "_" and not any(char.isdigit() for char in value):
        return value  # «T_{\text{в}}» → «Tв»
    if value.isalnum():
        return f"{mark}{value}"
    return f"{mark}({value})"  # «pV^(1,4)», «log_(0,25) 16»


class _Renderer:
    def __init__(self, source: str):
        self.s = source
        self.i = 0

    def render(self) -> str:
        out = self._until(None)
        return re.sub(r" {2,}", " ", out).strip()

    def _until(self, closing: str | None) -> str:
        out = []
        while self.i < len(self.s):
            char = self.s[self.i]
            if closing and char == closing:
                self.i += 1
                return "".join(out)
            if char == "\\":
                out.append(self._command())
            elif char == "{":
                self.i += 1
                out.append(self._until("}"))
            elif char in "^_":
                self.i += 1
                value = self._argument()
                if char == "^":
                    out.append("°" if value == "°" else _script(value, _SUPERSCRIPT, "^"))
                else:
                    out.append(_script(value, _SUBSCRIPT, "_"))
            elif char == "-":
                self.i += 1
                out.append("−")
            else:
                self.i += 1
                out.append(char)
        return "".join(out)

    def _argument(self) -> str:
        while self.i < len(self.s) and self.s[self.i] == " ":
            self.i += 1
        if self.i >= len(self.s):
            return ""
        char = self.s[self.i]
        if char == "{":
            self.i += 1
            return self._until("}")
        if char == "\\":
            return self._command()
        self.i += 1
        return "−" if char == "-" else char

    def _optional(self) -> str | None:
        if self.i < len(self.s) and self.s[self.i] == "[":
            end = self.s.index("]", self.i)
            value = _Renderer(self.s[self.i + 1:end]).render()
            self.i = end + 1
            return value
        return None

    def _command(self) -> str:
        self.i += 1  # backslash
        match = re.match(r"[A-Za-z]+", self.s[self.i:])
        if not match:
            char = self.s[self.i] if self.i < len(self.s) else ""
            self.i += 1
            return _SPACES.get(char, char)
        name = match.group()
        self.i += len(name)
        if name in ("frac", "dfrac", "tfrac"):
            numerator, denominator = self._argument(), self._argument()
            if name == "tfrac":  # mixed number «1\tfrac{1}{2}» stays «1 1/2»
                return f" {numerator}/{denominator}"
            return f"{_group(numerator)}/{_group(denominator)}"
        if name == "sqrt":
            index = self._optional()
            radicand = self._argument()
            sign = {None: "√", "3": "∛", "4": "∜"}.get(index)
            if sign is None:
                sign = index.translate(_SUPERSCRIPT) + "√"
            return sign + _group(radicand)
        if name in ("operatorname", "text", "mathrm"):
            return self._argument()
        if name == "vec":
            return self._argument() + "⃗"
        if name == "overrightarrow":
            return self._argument()
        if name in _DROP:
            return ""
        if name in _SPACES:
            return _SPACES[name]
        symbol = _SYMBOLS.get(name, name)
        if not symbol.isalpha():
            # «\cdot 5» and «\angle C»: the space only ended the command name.
            while self.i < len(self.s) and self.s[self.i] == " ":
                self.i += 1
        return symbol
