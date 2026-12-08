"""Quasi-identifiers for the strict profile (Sensitive and Secret; architecture §D step 5, ADR-5, ADR-37).

The architecture's strict profile "generalises quasi-identifiers (date → month, site → region)" to
cut re-identification from leftover context. In this build the standard profile already replaces
every detected date and place with a token, which hides more than a month or a region would. What
re-identifies a masked text is what the detectors leave in the clear: the weekday and the clock time
of a meeting, the gate, floor or villa number of a site, and the district it is in. The strict
profile finds those here and masks them as ``DATE`` and ``LOC`` tokens, which the gateway restores
in the answer like any other token, so the user loses nothing.

Rules only, no model: weekday names and clock times (English and Arabic), numbered parts of a
site (building, tower, floor, room, gate, villa, street, plot, block, sector, warehouse, berth, …),
and district names from ``config/quasi_identifiers.json`` (a gazetteer the organisation reviews like
its dictionaries).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..textnorm import fold_ci
from .dictionary import find_terms
from .spans import Span

_WEEKDAYS_EN = r"Mon(?:day)?|Tue(?:s(?:day)?)?|Wed(?:nesday)?|Thu(?:rs(?:day)?)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?"
_AR_DAYS = r"(?:إثنين|اثنين|ثلاثاء|أربعاء|اربعاء|خميس|جمعة|جمعه|سبت|أحد|احد)"
# The article or "يوم" is required: a bare أحد is also "one" or "someone".
_WEEKDAYS_AR = rf"(?:يوم\s+)?ال{_AR_DAYS}|يوم\s+{_AR_DAYS}"
_DIGIT = r"[0-9٠-٩]"
_TIME = (
    rf"(?<![\w:.]){_DIGIT}{{1,2}}:{_DIGIT}{{2}}(?:\s?(?:[AaPp]\.?[Mm]\.?|ص|م|صباحاً|صباحا|مساءً|مساء))?(?![\w:])"
    rf"|(?<![\w:.])(?:1[0-2]|0?[1-9])\s?(?:[AaPp]\.?[Mm]\.?)(?!\w)"
    rf"|الساعة\s+{_DIGIT}{{1,2}}(?::{_DIGIT}{{2}})?(?:\s+(?:صباحاً|صباحا|مساءً|مساء))?"
)
_SITE_EN = (
    r"Building|Bldg\.?|Tower|Floor|Room|Gate|Villa|Street|St\.|Road|Plot|Block|Sector|Warehouse|"
    r"Hangar|Berth|Pier|Office|Suite|Wing|Zone|Compound|Camp|Checkpoint|Substation|Pumping Station"
)
_SITE_AR = (
    r"مبنى|المبنى|برج|البرج|طابق|الطابق|غرفة|الغرفة|بوابة|البوابة|فيلا|الفيلا|شارع|قطعة|بلوك|قطاع|"
    r"مستودع|رصيف|وحدة|مكتب|جناح|منطقة|مخيم|نقطة تفتيش|محطة"
)
_SITE_NUMBER = rf"(?:No\.?\s*|رقم\s*|#\s*)?(?:[A-Z]{{1,2}}-?)?{_DIGIT}{{1,4}}[A-Z]?(?:-{_DIGIT}{{1,4}})?"

_WEEKDAY_RE = re.compile(rf"(?<!\w)(?:{_WEEKDAYS_EN})(?!\w)|(?<!\w)(?:{_WEEKDAYS_AR})(?!\w)", re.IGNORECASE)
_TIME_RE = re.compile(_TIME)
_SITE_RE = re.compile(rf"(?<!\w)(?:(?:{_SITE_EN})|(?:{_SITE_AR}))\s+{_SITE_NUMBER}(?!\w)", re.IGNORECASE)


class QuasiIdentifiers:
    """The strict profile's extra detector: weekdays, clock times, numbered site parts, districts."""

    def __init__(self, districts: dict[str, str] | None = None):
        # district name -> region (the region is documentation for reviewers; the token hides both)
        self.districts = dict(districts or {})
        self._terms = {name: "LOC" for name in self.districts}

    @classmethod
    def from_file(cls, path: Path) -> QuasiIdentifiers:
        """Load the district gazetteer (``{"districts": {name: region}}``); a missing file gives none."""
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        districts = {k: v for k, v in data.get("districts", {}).items() if not k.startswith("_")}
        return cls(districts)

    def detect(self, text: str) -> list[Span]:
        """Every quasi-identifier in ``text`` as a ``strict`` span (``DATE`` or ``LOC``)."""
        spans = [Span(m.start(), m.end(), "DATE", "strict", 1.0) for m in _WEEKDAY_RE.finditer(text)]
        spans += [Span(m.start(), m.end(), "DATE", "strict", 1.0) for m in _TIME_RE.finditer(text)]
        spans += [Span(m.start(), m.end(), "LOC", "strict", 1.0) for m in _SITE_RE.finditer(text)]
        spans += [Span(s.start, s.end, "LOC", "strict", 1.0) for s in find_terms(text, self._terms, "strict")]
        return sorted((s for s in spans if not _is_abbreviation_word(text, s)), key=lambda s: (s.start, -s.end))


def _is_abbreviation_word(text: str, span: Span) -> bool:
    """``Sat``, ``Sun``, ``Wed``… are also English words ("she sat", "the sun"): a three-letter
    weekday counts only when capitalised and not at the start of a sentence."""
    value = text[span.start : span.end].rstrip(".")
    if span.type != "DATE" or len(value) != 3 or not value.isascii():
        return False
    if not value[0].isupper():
        return True
    before = text[: span.start].rstrip()
    return not before or before[-1] in ".!?\n" or fold_ci(value) in {"sun", "sat", "wed"}
