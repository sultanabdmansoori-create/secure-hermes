"""Deterministic recognisers for UAE identifiers, contacts, amounts and dates.

All patterns run on the offset-preserving fold of the text (see ``textnorm.fold``), so Arabic-
Indic digits and Arabic letter variants match the same patterns as their ASCII forms. Checksum
validation (Luhn for Emirates ID, ISO 7064 mod-97 for IBAN) raises the score; a failed checksum
still masks the value at a lower score, because the filter favours recall.
"""
from __future__ import annotations

import re

from ..textnorm import digits_only, find_base64, fold
from .spans import Span

_MONTHS_EN = ("January February March April May June July August September October November "
              "December Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec").split()
_MONTHS_AR = [fold(m) for m in "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر".split()]
_MONTH_ALT = "|".join(sorted(_MONTHS_EN + _MONTHS_AR, key=len, reverse=True))
_DATE_ANCHOR = re.compile(rf"\d{{4}}|\d{{1,2}}\s?[/.\-]\s?\d{{1,2}}|(?<!\w)(?:{_MONTH_ALT})(?!\w)", re.I)


def looks_like_date(text: str) -> bool:
    """True when a proposed DATE span names a month, a year or a numeric day/month (not a duration)."""
    return bool(_DATE_ANCHOR.search(fold(text)))

_SEP = r"[-\s]?"
# A number with optional thousands separators; never ends on a separator ("58,405,000," -> "58,405,000").
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"


def luhn_valid(number: str) -> bool:
    """Luhn checksum over all digits, check digit last."""
    digits = [int(d) for d in number]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            d = d - 9 if d > 9 else d
        total += d
    return len(digits) > 1 and total % 10 == 0


def iban_valid(iban: str) -> bool:
    """ISO 13616 / ISO 7064 mod-97 check."""
    compact = re.sub(r"\s", "", iban).upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{8,30}", compact):
        return False
    rearranged = compact[4:] + compact[:4]
    numeric = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(numeric) % 97 == 1


# (type, pattern, validator or None)
_RULES: list[tuple[str, re.Pattern[str], object]] = [
    ("ID", re.compile(rf"\b784{_SEP}\d{{4}}{_SEP}\d{{7}}{_SEP}\d\b"), lambda s: luhn_valid(digits_only(s))),
    ("IBAN", re.compile(r"\bAE\d{2}(?:\s?\d{4}){4}\s?\d{3}\b", re.I), iban_valid),
    ("TRN", re.compile(rf"\b100{_SEP}?\d{{4}}{_SEP}?\d{{4}}{_SEP}?\d{{4}}\b"), None),
    ("CONTACT", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), None),
    ("CONTACT", re.compile(r"(?:\+|00)971[\s-]?\d{1,2}[\s-]?\d{3}[\s-]?\d{4}\b"), None),
    ("CONTACT", re.compile(r"(?<![\d+])0(?:5[024568]|[234679])[\s-]?\d{3}[\s-]?\d{4}\b"), None),
    ("AMOUNT", re.compile(
        rf"(?:AED|Dhs?|USD|US\$|\$|EUR|€|GBP|£)\s?(?:{_NUM})(?:\s?(?:million|billion|bn|mn|m|k)\b)?", re.I), None),
    ("AMOUNT", re.compile(
        rf"(?:{_NUM})\s?(?:million|billion|bn|mn)?\s?(?:AED|dirhams?|USD|dollars)\b", re.I), None),
    ("AMOUNT", re.compile(rf"(?:{_NUM})\s?(?:مليون\s|مليار\s|الف\s|ألف\s)?(?:درهم|دولار)"), None),
    ("DATE", re.compile(rf"\b\d{{1,2}}\s(?:{_MONTH_ALT})\s\d{{4}}\b", re.I), None),
    ("DATE", re.compile(rf"\b(?:{_MONTH_ALT})\s\d{{1,2}},?\s\d{{4}}\b", re.I), None),
    ("DATE", re.compile(r"\b\d{4}-\d{2}-\d{2}\b"), None),
    ("DATE", re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b"), None),
]

# Values that the rules above should never mask on their own (e.g. a bare year).
_MIN_LEN = 4


def detect_rules(text: str) -> list[Span]:
    """Run every rule on the folded text. Offsets are valid in the original text."""
    folded = fold(text)
    spans: list[Span] = []
    for span_type, pattern, validator in _RULES:
        for m in pattern.finditer(folded):
            value = m.group(0)
            if len(value.strip()) < _MIN_LEN:
                continue
            score = 1.0
            if validator is not None and not validator(value):
                score = 0.7  # pattern without a valid checksum: still masked, flagged as weaker
            spans.append(Span(m.start(), m.end(), span_type, "rule", score))
    spans.extend(detect_encoded(text))
    return spans


def detect_encoded(text: str) -> list[Span]:
    """Base64 blobs whose decoded text contains something a rule recognises."""
    return [
        Span(start, end, "ENCODED", "rule", 1.0)
        for start, end, decoded in find_base64(text)
        if _detect_plain(decoded)
    ]


def _detect_plain(text: str) -> list[Span]:
    folded = fold(text)
    return [
        Span(m.start(), m.end(), t, "rule")
        for t, p, _ in _RULES
        for m in p.finditer(folded)
        if len(m.group(0).strip()) >= _MIN_LEN
    ]


# ---------------------------------------------------------------- Arabic head-noun expansion

# Words that head an Arabic organisation name. EXP-1's two misses were Arabic company names
# built from common words (e.g. "تقنيات الرمال والبحر"), which GLiNER does not see as names.
_AR_HEADS = [fold(w) for w in (
    "شركة", "هيئة", "مرافق", "تقنيات", "أنظمة", "هندسة", "لوجستيات", "دائرة", "مكتب", "مجلس",
    "مؤسسة", "وزارة", "مجموعة", "مصرف", "بنك", "جهاز", "سلطة", "مركز",
)]
# Words and particles that end a name: prepositions, conjunction-led verbs, common clause words.
_AR_STOP = {fold(w) for w in (
    "في", "من", "إلى", "الى", "على", "عن", "مع", "بين", "بقيمة", "بمبلغ", "عرضا", "عرضاً", "عقد",
    "بسبب", "بتاريخ", "التي", "الذي", "وقد", "قد", "تم", "هو", "هي", "لأعمال", "لاعمال", "حيث",
)}
# A head noun after one of these is a common noun ("أي شركة قدمت" = "which company submitted"),
# not the start of a name. Found in the 2026-11-08 evaluation: without this, Arabic questions
# were masked into "أي [ORG_3]" and the cloud model could not tell what was asked.
_AR_DETERMINERS = {fold(w) for w in (
    "أي", "أية", "كل", "هذه", "هذا", "تلك", "ذلك", "أحد", "إحدى", "أكثر", "أقل", "أفضل", "اسم", "نوع",
    "عدة", "بعض",
)}


def _is_determiner(word: str) -> bool:
    """True for a determiner, also with attached conjunction/preposition prefixes (وبأي, لكل)."""
    for prefix in ("", "و", "ف", "ب", "ل", "وب", "ول", "فب", "فل"):
        if word.startswith(prefix) and word[len(prefix):] in _AR_DETERMINERS:
            return True
    return False
_AR_WORD = re.compile(r"[ء-ي٠-٩۰-۹\w]+")


def detect_arabic_org_heads(text: str, max_words: int = 3) -> list[Span]:
    """Mark ``<head noun> + up to 3 words`` as an organisation, stopping at a stop word or
    punctuation. Over-masks some generic phrases; the trade-off favours recall (§L EXP-1)."""
    folded = fold(text)
    spans = []
    words = list(_AR_WORD.finditer(folded))
    for i, w in enumerate(words):
        if w.group(0) not in _AR_HEADS:
            continue
        if i > 0 and _is_determiner(words[i - 1].group(0)) and not folded[words[i - 1].end():w.start()].strip():
            continue
        end = w.end()
        taken = 0
        for nxt in words[i + 1:]:
            gap = folded[end:nxt.start()]
            if gap.strip() or taken >= max_words or nxt.group(0) in _AR_STOP:
                break
            end, taken = nxt.end(), taken + 1
        if taken:
            spans.append(Span(w.start(), end, "ORG", "rule", 0.6))
    return spans
