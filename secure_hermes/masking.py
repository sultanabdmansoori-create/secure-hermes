"""Replace spans with session tokens and add local rank tags (ADR-2).

Rank tags tell the cloud model the *order* of masked amounts and dates without revealing any
value, e.g. ``[AMOUNT_1] (higher amount)``. EXP-1b measured this form at 24/24 correct on
"which offer is lower" questions, against 15/24 for bare tokens.
"""

from __future__ import annotations

import re
from datetime import date

from .sanitizer.spans import Span
from .textnorm import fold
from .vault import SessionVault

_CALC_SPAN = re.compile(r"<calc:[^<>]{1,300}>")
TOKEN_RE = re.compile(r"\[(PERSON|ORG|LOC|CODENAME|ID|IBAN|TRN|CONTACT|AMOUNT|DATE|ENCODED)_(\d{1,4})\]")
# A token's own text, with or without brackets and in any case ("[PERSON_1]", "person_1"): never a
# sensitive value. A user who types a token, or a detector that flags one, must not put it in the
# vault, where the guard would then find it inside the gateway's own tokens (ADR-32).
TOKEN_LIKE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:PERSON|ORG|LOC|CODENAME|ID|IBAN|TRN|CONTACT|AMOUNT|DATE|ENCODED)_\d{1,4}(?!\d)"
)


def mask_text(text: str, spans: list[Span], vault: SessionVault) -> str:
    """Replace each (non-overlapping, sorted) span with its session token."""
    out, pos = [], 0
    for s in spans:
        out.append(text[pos : s.start])
        out.append(vault.token_for(s.type, text[s.start : s.end]))
        pos = s.end
    out.append(text[pos:])
    return "".join(out)


# ---------------------------------------------------------------- value parsing (local only)

_MULT = {
    "k": 1e3,
    "thousand": 1e3,
    "ألف": 1e3,
    "الف": 1e3,
    "m": 1e6,
    "mn": 1e6,
    "million": 1e6,
    "مليون": 1e6,
    "bn": 1e9,
    "billion": 1e9,
    "مليار": 1e9,
}
_CURRENCY = [
    ("USD", r"USD|US\$|\$|dollars?|دولار"),
    ("EUR", r"EUR|€"),
    ("GBP", r"GBP|£"),
    ("AED", r"AED|Dhs?|dirhams?|درهم"),
]


def parse_amount(value: str) -> tuple[str, float] | None:
    """``(currency, amount)`` from a masked amount string, or None if it does not parse."""
    f = fold(value)
    m = re.search(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", f)
    if not m:
        return None
    number = float(m.group(0).replace(",", ""))
    tail = f[m.end() :].strip().lower()
    for word, mult in _MULT.items():
        if re.match(rf"{re.escape(word)}\b", tail) or tail.startswith(word + " "):
            number *= mult
            break
    currency = "AED"
    for code, pattern in _CURRENCY:
        if re.search(pattern, f, re.I):
            currency = code
            break
    return currency, number


_MONTHS = {}
for i, names in enumerate(
    [
        ("january", "jan", "يناير"),
        ("february", "feb", "فبراير"),
        ("march", "mar", "مارس"),
        ("april", "apr", "أبريل"),
        ("may", "مايو"),
        ("june", "jun", "يونيو"),
        ("july", "jul", "يوليو"),
        ("august", "aug", "أغسطس"),
        ("september", "sep", "sept", "سبتمبر"),
        ("october", "oct", "أكتوبر"),
        ("november", "nov", "نوفمبر"),
        ("december", "dec", "ديسمبر"),
    ],
    start=1,
):
    for n in names:
        _MONTHS[fold(n)] = i


def parse_date(value: str) -> date | None:
    """Parse the date formats the rules recognise (day-first for numeric dates, as in the UAE)."""
    f = fold(value).strip().lower()
    try:
        if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", f):
            return date(int(m[1]), int(m[2]), int(m[3]))
        if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", f):
            return date(int(m[3]), int(m[2]), int(m[1]))
        if m := re.fullmatch(r"(\d{1,2})\s(\S+)\s(\d{4})", f):
            month = _MONTHS.get(m[2])
            return date(int(m[3]), month, int(m[1])) if month else None
        if m := re.fullmatch(r"(\S+)\s(\d{1,2}),?\s(\d{4})", f):
            month = _MONTHS.get(m[1])
            return date(int(m[3]), month, int(m[2])) if month else None
    except ValueError:
        return None
    return None


# ---------------------------------------------------------------- rank tags


def compute_rank_tags(tokens: set[str], vault: SessionVault) -> dict[str, str]:
    """Rank tags for the AMOUNT and DATE tokens present in one outbound payload."""
    tags: dict[str, str] = {}
    amounts: dict[str, list[tuple[float, str]]] = {}
    dates: list[tuple[date, str]] = []
    for token in tokens:
        span_type = vault.type_of(token)
        original = vault.reveal(token)
        if original is None:
            continue
        if span_type == "AMOUNT" and (parsed := parse_amount(original)):
            amounts.setdefault(parsed[0], []).append((parsed[1], token))
        elif span_type == "DATE" and (d := parse_date(original)):
            dates.append((d, token))

    multi_currency = len(amounts) > 1
    for currency, values in amounts.items():
        noun = f"{currency} amount" if multi_currency else "amount"
        tags.update(_rank(values, noun, ("higher", "lower"), descending=True, first="highest"))
    tags.update(_rank(dates, "date", ("later", "earlier"), descending=False, first="earliest"))
    return tags


def _rank(values, noun: str, pair: tuple[str, str], *, descending: bool, first: str) -> dict[str, str]:
    if len(values) < 2:
        return {}
    ordered = sorted({v for v, _ in values}, reverse=descending)
    tags = {}
    if len(values) == 2:
        (v1, t1), (v2, t2) = values
        if v1 == v2:
            return {t1: f"same {noun}", t2: f"same {noun}"}
        hi, lo = pair  # "higher"/"lower" or "later"/"earlier"
        bigger, smaller = (t1, t2) if v1 > v2 else (t2, t1)
        return {bigger: f"{hi} {noun}", smaller: f"{lo} {noun}"}
    for v, t in values:
        tags[t] = f"{noun} rank {ordered.index(v) + 1} of {len(ordered)}, 1 = {first}"
    return tags


def apply_rank_tags(text: str, tags: dict[str, str]) -> str:
    """Insert ``(tag)`` after each tagged token."""
    if not tags:
        return text

    formulas = [(f.start(), f.end()) for f in _CALC_SPAN.finditer(text)]

    def tag(m: re.Match) -> str:
        token = m.group(0)
        if token not in tags or RANK_TAG_RE.match(m.string, m.end()):  # the model wrote a tag already
            return token
        if any(a < m.start() < b for a, b in formulas):  # inside the model's own <calc:> formula
            return token
        return f"{token} ({tags[token]})"

    return TOKEN_RE.sub(tag, text)


RANK_TAG_RE = re.compile(
    r"\s?\((?:higher|lower|same|later|earlier)(?: [A-Z]{3})? (?:amount|date)\)"
    r"|\s?\((?:[A-Z]{3} )?(?:amount|date) rank \d{1,3} of \d{1,3}, 1 = (?:highest|earliest)\)"
)
