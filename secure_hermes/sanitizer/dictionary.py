"""Term lists: organisation dictionaries (always masked) and an allowlist (never masked).

Dictionaries hold names the organisation knows are sensitive, such as project codenames and
vendor-registry entries. The allowlist holds public product and vendor names that statistical
detectors would otherwise flag in every Hermes system prompt (e.g. "Hermes", "Nous Research").
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..textnorm import blank_escapes, fold_ci, norm
from .spans import Span

# Arabic writes its one-letter particles onto the next word: و and ف (and), ب (with), ل (to),
# ك (like), also two together ("ول", "وب"). A name after one starts in the middle of a written
# word: "ناصر الهاجري وجاسم النيادي". The frozen set's second pass (2026-12-11) found 30 names the
# local model had proposed and this matcher then could not place, so they left in clear.
_AR_START = re.compile(r"[\u0621-\u064A]")
_PROCLITIC_START = r"(?:(?<![\w])|(?<=(?<![\w])[وفبلك])|(?<=(?<![\w])[وف][بلك]))"


def _boundary_pattern(term: str) -> re.Pattern[str]:
    # Word boundaries that also work for Arabic: not preceded/followed by a letter or digit. An
    # Arabic term may also start right after a proclitic; the particle itself stays outside the span.
    folded = fold_ci(term)
    start = _PROCLITIC_START if _AR_START.match(folded) else r"(?<![\w])"
    return re.compile(rf"{start}{re.escape(folded)}(?![\w])")


def find_terms(text: str, terms: dict[str, str], source: str, score: float = 1.0) -> list[Span]:
    """Find every occurrence of ``terms`` (original -> type) in ``text``, case-insensitively.
    JSON escapes count as word boundaries (``textnorm.blank_escapes``)."""
    folded = fold_ci(blank_escapes(text))
    spans = []
    for term, span_type in terms.items():
        if len(term.strip()) < 3:
            continue
        for m in _boundary_pattern(term).finditer(folded):
            spans.append(Span(m.start(), m.end(), span_type, source, score))
    return spans


class Dictionary:
    """Organisation dictionaries loaded from ``config/dictionaries/*.json`` ({TYPE: [terms]})."""

    def __init__(self, directory: Path):
        self.terms: dict[str, str] = {}
        if directory.exists():
            for path in sorted(directory.glob("*.json")):
                data = json.loads(path.read_text(encoding="utf-8"))
                for span_type, terms in data.items():
                    if span_type.startswith("_"):
                        continue
                    for term in terms:
                        self.terms[term] = span_type

    def detect(self, text: str) -> list[Span]:
        """Every dictionary term in ``text``, as ``dict`` spans (case-insensitive, whole words only)."""
        return find_terms(text, self.terms, "dict")


class Allowlist:
    """Public terms that are never masked by statistical detectors (rules still apply)."""

    def __init__(self, path: Path):
        terms = json.loads(path.read_text(encoding="utf-8")).get("terms", []) if path.exists() else []
        self._terms = {norm(t) for t in terms}

    def allows(self, value: str) -> bool:
        """True if ``value``, normalised, is exactly an allowlisted term."""
        return norm(value) in self._terms
