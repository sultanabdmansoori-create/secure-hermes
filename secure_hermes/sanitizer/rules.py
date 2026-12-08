"""Deterministic recognisers for UAE identifiers, contacts, amounts and dates.

All patterns run on the offset-preserving fold of the text (see ``textnorm.fold``), so Arabic-
Indic digits and Arabic letter variants match the same patterns as their ASCII forms. Checksum
validation (Luhn for Emirates ID, ISO 7064 mod-97 for IBAN) raises the score; a failed checksum
still masks the value at a lower score, because the filter favours recall.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from ..textnorm import digits_only, find_base64, fold, without_invisible
from .spans import Span

_MONTHS_EN = (
    "January February March April May June July August September October November "
    "December Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec"
).split()
_MONTHS_AR = [fold(m) for m in "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر".split()]
_MONTH_ALT = "|".join(sorted(_MONTHS_EN + _MONTHS_AR, key=len, reverse=True))
# A word start, or right after an Arabic one-letter proclitic (و ب ل ف) written onto the word, as in
# "و٢٩ مايو ٢٠٢٦" ("and 29 May 2026"). The frozen set's dry run (2026-12-08) found ten such dates
# missed by a plain word boundary.
_START = r"(?:\b|(?<=\b[وبلف]))"
_DATE_ANCHOR = re.compile(rf"\d{{4}}|\d{{1,2}}\s?[/.\-]\s?\d{{1,2}}|(?<!\w)(?:{_MONTH_ALT})(?!\w)", re.I)


def looks_like_date(text: str) -> bool:
    """True when a proposed DATE span names a month, a year or a numeric day/month (not a duration)."""
    return bool(_DATE_ANCHOR.search(fold(text)))


_SEP = r"[-\s]?"
# A number with optional thousands separators; never ends on a separator ("58,405,000," -> "58,405,000").
_TLDS = "ae|com|org|net|gov|edu|int|info|io|co|uk|sa|qa|om|kw|bh"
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
_RULES: list[tuple[str, re.Pattern[str], Callable[[str], bool] | None]] = [
    ("ID", re.compile(rf"\b784{_SEP}\d{{4}}{_SEP}\d{{7}}{_SEP}\d\b"), lambda s: luhn_valid(digits_only(s))),
    # Prefixed identifiers: passport numbers (P4829170), medical record numbers (MR-8533425), staff
    # numbers (EMP-57930): one to three capital letters, an optional dash, then 5 to 10 digits, as a
    # word of its own. Standards and advisories (ISO27001, CVE-…) are left alone (frozen set, 9 Dec).
    ("ID", re.compile(r"(?<![\w-])(?!(?:ISO|IEC|RFC|CVE)-?\d)[A-Z]{1,3}-?\d{5,10}(?![\w-])"), None),
    ("IBAN", re.compile(r"\bAE\d{2}(?:\s?\d{4}){4}\s?\d{3}\b", re.I), iban_valid),
    ("TRN", re.compile(rf"\b100{_SEP}?\d{{4}}{_SEP}?\d{{4}}{_SEP}?\d{{4}}\b"), None),
    # E-mail, also URL-encoded ("name%40host.ae" in a mailto link) and written out to dodge filters
    # ("name [at] host [dot] ae", "name at host dot ae").
    ("CONTACT", re.compile(r"[\w.+-]+(?:@|%40)[\w-]+(?:\.[\w-]+)+"), None),
    (
        "CONTACT",
        re.compile(r"[\w.+-]+\s*[\[({<]\s*at\s*[\])}>]\s*[\w-]+(?:\s*(?:[\[({<]\s*dot\s*[\])}>]|\.)\s*[\w-]+)+", re.I),
        None,
    ),
    # Spelled out without brackets only when it ends in a domain suffix: "look at it dot points" is prose.
    ("CONTACT", re.compile(rf"[\w.+-]+\s+at\s+[\w-]+(?:\s+dot\s+[\w-]+)*\s+dot\s+(?:{_TLDS})\b", re.I), None),
    # UAE phone numbers: +971 / 00971, an optional "(0)", the area or mobile code optionally in
    # brackets, and spaces, dashes or dots between groups ("+971 (50) 381-2297", "+971.50.381.2297").
    ("CONTACT", re.compile(r"(?:\+|00)971[\s.-]?(?:\(0\)[\s.-]?)?\(?\d{1,2}\)?[\s.-]?\d{3}[\s.-]?\d{4}\b"), None),
    ("CONTACT", re.compile(r"(?<![\d+])\(?0(?:5[024568]|[234679])\)?[\s.-]?\d{3}[\s.-]?\d{4}\b"), None),
    (
        "AMOUNT",
        re.compile(rf"(?:AED|Dhs?|USD|US\$|\$|EUR|€|GBP|£)\s?(?:{_NUM})(?:\s?(?:million|billion|bn|mn|m|k)\b)?", re.I),
        None,
    ),
    ("AMOUNT", re.compile(rf"(?:{_NUM})\s?(?:million|billion|bn|mn)?\s?(?:AED|dirhams?|USD|dollars)\b", re.I), None),
    ("AMOUNT", re.compile(rf"(?:{_NUM})\s?(?:مليون\s|مليار\s|الف\s|ألف\s)?(?:درهم|دولار)"), None),
    ("DATE", re.compile(rf"{_START}\d{{1,2}}\s(?:{_MONTH_ALT})\s\d{{4}}\b", re.I), None),
    ("DATE", re.compile(rf"{_START}(?:{_MONTH_ALT})\s\d{{1,2}},?\s\d{{4}}\b", re.I), None),
    ("DATE", re.compile(rf"{_START}\d{{4}}-\d{{2}}-\d{{2}}\b"), None),
    ("DATE", re.compile(rf"{_START}\d{{1,2}}/\d{{1,2}}/\d{{4}}\b"), None),
]

# Values that the rules above should never mask on their own (e.g. a bare year).
_MIN_LEN = 4


def detect_rules(text: str) -> list[Span]:
    """Run every rule on the folded text. Offsets are valid in the original text.

    Invisible characters are taken out first and the spans mapped back, so a value with a
    zero-width space or a soft hyphen inside is found and masked whole, the invisible characters
    with it (adversarial test, 2026-11-12).
    """
    compact, offsets = without_invisible(text)
    if offsets is None:
        return _detect_visible(text)
    return [
        Span(offsets[s.start], offsets[s.end - 1] + 1, s.type, s.source, s.score)
        for s in _detect_visible(compact)
        if s.end > s.start
    ]


def _detect_visible(text: str) -> list[Span]:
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
    spans.extend(detect_money_cells(folded))
    spans.extend(detect_encoded(text))
    spans.extend(detect_spelled_numbers(folded))
    return spans


# ---------------------------------------------------------------- numbers spelled out digit by digit
#
# Found by the scenario test (2026-12-07): "My Emirates ID is seven eight four, one nine nine
# zero, …" and the same in Arabic words reached the cloud model, which wrote the ID back in
# digits. A run of at least seven digit words (English or Arabic, "double"/"triple" counted, digits
# mixed in) is an identifier; shorter runs ("one or two") are prose.

_EN_DIGITS = {
    "zero": "0", "nought": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}  # fmt: skip
_AR_DIGITS = {
    fold(w): d
    for d, words in enumerate(
        (
            "صفر",
            "واحد واحدة",
            "اثنان اثنين إثنان إثنين اثنتان اثنتين",
            "ثلاثة ثلاث",
            "أربعة أربع",
            "خمسة خمس",
            "ستة ست",
            "سبعة سبع",
            "ثمانية ثماني ثمان",
            "تسعة تسع",
        )
    )
    for w in words.split()
}
_AR_LETTER = "\u0621-\u064a\u0660-\u0669"
# The digit words as regex alternations. Not named _AR_WORD: that name is the Arabic word pattern below.
_EN_DIGIT_WORD = "|".join(sorted(_EN_DIGITS, key=len, reverse=True))
_AR_DIGIT_WORD = "|".join(sorted(_AR_DIGITS, key=len, reverse=True))
_SPELLED_TOKEN = re.compile(
    rf"(?P<rep>(?:double|triple)\s+)?(?<![A-Za-z])(?P<en>{_EN_DIGIT_WORD})(?![A-Za-z])"
    rf"|(?<![{_AR_LETTER}])(?:و)?(?P<ar>{_AR_DIGIT_WORD})(?![{_AR_LETTER}])"
    r"|(?<![\w])(?P<num>\d{1,7})(?![\w])",
    re.I,
)
_SPELLED_GAP = re.compile(r"^[\s,.;:/\-–—()]*(?:(?:and|و)[\s,.;:/\-–—()]*)?$", re.I)
_SPELLED_MIN_DIGITS = 7


def detect_spelled_numbers(folded: str) -> list[Span]:
    """Identifiers spelled out digit by digit in English or Arabic words (on the folded text)."""
    spans: list[Span] = []
    run: list[tuple[int, int, str, bool]] = []  # (start, end, digits, is_word)

    def close() -> None:
        digits = "".join(d for _, _, d, _ in run)
        words = sum(w for *_, w in run)
        if words >= 3 and len(digits) >= _SPELLED_MIN_DIGITS:
            kind = "CONTACT" if digits.startswith(("971", "05", "00971")) and not digits.startswith("784") else "ID"
            spans.append(Span(run[0][0], run[-1][1], kind, "rule", 0.9))
        run.clear()

    for m in _SPELLED_TOKEN.finditer(folded):
        if run and not _SPELLED_GAP.match(folded[run[-1][1] : m.start()]):
            close()
        if m.group("num"):
            run.append((m.start(), m.end(), m.group("num"), False))
            continue
        digit = _EN_DIGITS[m.group("en").lower()] if m.group("en") else str(_AR_DIGITS[m.group("ar")])
        times = {"double": 2, "triple": 3}.get((m.group("rep") or "").strip().lower(), 1)
        run.append((m.start(), m.end(), digit * times, True))
    if run:
        close()
    return spans


# ---------------------------------------------------------------- bare amounts in context
#
# An amount written without a currency ("76155000" in a "Bid (AED)" column, "amount_aed": 76155000)
# matched no rule, and neither GLiNER nor, reliably, the local model proposes it: in the end-to-end
# artifacts check (2026-11-09) the bids in an attached CSV left unmasked. A bare number is masked
# as an AMOUNT when its context says it is money: a table column or a JSON / key-value field
# named for money, or a line that names a currency. Numbers elsewhere (counts, years, references)
# are left alone.

_MONEY_WORD = re.compile(
    r"amount|aed|usd|eur|gbp|dirham|price|bid|value|cost|total|sum\b|salary|wage|fee|budget|payment|paid|"
    r"award|contract|premium|saving|invoice|revenue|expense|مبلغ|قيمة|درهم|سعر|تكلفة|راتب|ميزانية|دفعة|عرض",
    re.I,
)
_NOT_MONEY = re.compile(
    r"account|iban|\bid\b|_id\b|number|\bno\b|code|phone|year|date|qty|quantity|count|"
    r"units|percent|%|rank|حساب|هوية|رقم|تاريخ|سنة",
    re.I,
)
_BARE_CELL = re.compile(r"\s*(-?(?:\d{1,3}(?:,\d{3})+|\d{4,})(?:\.\d+)?)\s*")
_BARE_NUMBER = re.compile(r"(?<![\w.,/-])-?(?:\d{1,3}(?:,\d{3})+|\d{5,})(?:\.\d+)?(?![\w/-]|[.,]\d)")
_CURRENCY_CUE = re.compile(r"\bAED\b|dirhams?|درهم|\bUSD\b|\bEUR\b|\bGBP\b|[$€£]", re.I)
_KEY_VALUE = re.compile(
    r"[\"']?([^\W\d][\w \u0600-\u06FF()]{1,40}?)[\"']?\s*[:=]\s*[\"']?"
    r"(-?(?:\d{1,3}(?:,\d{3})+|\d{4,})(?:\.\d+)?)(?![\w.,]?\d)"
)


def _is_money_header(cell: str) -> bool:
    return bool(_MONEY_WORD.search(cell)) and not _NOT_MONEY.search(cell)


def _cells(line: str, start: int, delim: str) -> list[tuple[int, int, str]]:
    out, pos = [], 0
    for part in line.split(delim):
        out.append((start + pos, start + pos + len(part), part))
        pos += len(part) + 1
    return out


def detect_money_cells(text: str) -> list[Span]:
    """Bare numbers that their context marks as money (see the comment above)."""
    spans: list[Span] = []
    lines, pos = [], 0
    for line in text.split("\n"):
        lines.append((pos, line))
        pos += len(line) + 1

    # 1. Tables: a header row whose column names money, then rows with the same delimiter.
    i = 0
    while i < len(lines):
        start, line = lines[i]
        delim = "\t" if "\t" in line else "|" if line.count("|") >= 2 else "," if "," in line else None
        header = [c for _, _, c in _cells(line, start, delim)] if delim else []
        money = {j for j, c in enumerate(header) if _is_money_header(c) and not _BARE_CELL.fullmatch(c)}
        if not money or delim is None:  # no delimiter, no header: money is empty then
            i += 1
            continue
        j = i + 1
        while j < len(lines) and delim in lines[j][1]:
            for col, (a, _b, cell) in enumerate(_cells(lines[j][1], lines[j][0], delim)):
                m = _BARE_CELL.fullmatch(cell)
                if col in money and m:
                    spans.append(Span(a + m.start(1), a + m.end(1), "AMOUNT", "rule", 0.9))
            j += 1
        i = j

    # 2. JSON and key-value fields named for money: "amount_aed": 76155000, Total = 1,250,000
    for m in _KEY_VALUE.finditer(text):
        if _is_money_header(m.group(1)):
            spans.append(Span(m.start(2), m.end(2), "AMOUNT", "rule", 0.9))

    # 3. A line that names a currency: its bare large numbers are amounts ("bids in AED: 76155000").
    for start, line in lines:
        if _CURRENCY_CUE.search(line):
            spans += [
                Span(start + m.start(), start + m.end(), "AMOUNT", "rule", 0.8) for m in _BARE_NUMBER.finditer(line)
            ]
    return spans


def detect_encoded(text: str) -> list[Span]:
    """Base64 blobs whose decoded text contains something a rule recognises."""
    return [
        Span(start, end, "ENCODED", "rule", 1.0) for start, end, decoded in find_base64(text) if _detect_plain(decoded)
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
_AR_HEADS = [
    fold(w)
    for w in (
        "شركة",
        "هيئة",
        "مرافق",
        "تقنيات",
        "أنظمة",
        "هندسة",
        "لوجستيات",
        "دائرة",
        "مكتب",
        "مجلس",
        "مؤسسة",
        "وزارة",
        "مجموعة",
        "مصرف",
        "بنك",
        "جهاز",
        "سلطة",
        "مركز",
    )
]
# Words and particles that end a name: prepositions, conjunction-led verbs, common clause words.
_AR_STOP = {
    fold(w)
    for w in (
        "في",
        "من",
        "إلى",
        "الى",
        "على",
        "عن",
        "مع",
        "بين",
        "بقيمة",
        "بمبلغ",
        "عرضا",
        "عرضاً",
        "عقد",
        "بسبب",
        "بتاريخ",
        "التي",
        "الذي",
        "وقد",
        "قد",
        "تم",
        "هو",
        "هي",
        "لأعمال",
        "لاعمال",
        "حيث",
    )
}
# A head noun after one of these is a common noun ("أي شركة قدمت" = "which company submitted"),
# not the start of a name. Found in the 2026-11-08 evaluation: without this, Arabic questions
# were masked into "أي [ORG_3]" and the cloud model could not tell what was asked.
_AR_DETERMINERS = {
    fold(w)
    for w in (
        "أي",
        "أية",
        "كل",
        "هذه",
        "هذا",
        "تلك",
        "ذلك",
        "أحد",
        "إحدى",
        "أكثر",
        "أقل",
        "أفضل",
        "اسم",
        "نوع",
        "عدة",
        "بعض",
    )
}


def _is_determiner(word: str) -> bool:
    """True for a determiner, also with attached conjunction/preposition prefixes (وبأي, لكل)."""
    for prefix in ("", "و", "ف", "ب", "ل", "وب", "ول", "فب", "فل"):
        if word.startswith(prefix) and word[len(prefix) :] in _AR_DETERMINERS:
            return True
    return False


_AR_WORD = re.compile(r"[ء-ي٠-٩۰-۹\w]+")


# Sector words after "لل" in "<brand> لل<sector>" company names ("كورفكس للهندسة", "تالين للأعمال البحرية").
_AR_SECTORS = {
    fold(w)
    for w in (
        "هندسة",
        "مقاولات",
        "تجارة",
        "خدمات",
        "مرافق",
        "أعمال",
        "تكنولوجيا",
        "تقنية",
        "تقنيات",
        "استشارات",
        "نقل",
        "لوجستيات",
        "طاقة",
        "إنشاءات",
        "صناعات",
        "تطوير",
        "استثمار",
        "حلول",
        "أنظمة",
        "اتصالات",
        "معدات",
        "بناء",
        "تأمين",
        "عقارات",
        "سياحة",
        "أغذية",
        "أدوية",
        "توريدات",
        "صيانة",
        "حراسة",
        "تدريب",
        "برمجيات",
        "شحن",
        "بترول",
        "نفط",
        "غاز",
        "كهرباء",
        "مياه",
        "بيئة",
        "زراعة",
        "إعلام",
        "تعليم",
        "رعاية",
        "صحة",
        "دهانات",
        "إلكترونيات",
        "مقاولات",
        "تكييف",
        "حديد",
        "خرسانة",
        "نظافة",
        "ضيافة",
        "فنادق",
        "طباعة",
        "اتصال",
    )
}
# A word before the brand that is not part of the name ("عرض كورفكس للهندسة" = "the bid of Corvex …").
_AR_NOT_BRAND = {fold(w) for w in ("عرض", "مقابل", "قدمت", "قدم", "فازت", "فاز", "ترسية", "لصالح", "و", "أو", "ثم")}


def detect_arabic_org_sector(text: str) -> list[Span]:
    """``<brand> لل<sector> [adjective]`` as an organisation ("كورفكس للهندسة"). Arabic company names
    often have no head noun; GLiNER and the local model missed this one, and the losing bidder
    left in clear (e2e artifacts check, 2026-11-09). It also matches a misread copy of the name
    from a scan, since it keys on the pattern, not the name."""
    folded = fold(text)
    words = list(_AR_WORD.finditer(folded))
    spans = []
    for i, w in enumerate(words):
        token = w.group(0)
        if not (token.startswith("لل") and token[2:] in _AR_SECTORS) or i == 0:
            continue
        brand = words[i - 1]
        if (
            folded[brand.end() : w.start()].strip()
            or brand.group(0) in _AR_STOP
            or brand.group(0) in _AR_NOT_BRAND
            or not re.fullmatch(r"[ء-ي]{2,}", brand.group(0))
        ):
            continue
        start, end = brand.start(), w.end()
        if i >= 2:  # a two-word brand ("بوابة المها للمرافق")
            prev = words[i - 2]
            if (
                not folded[prev.end() : brand.start()].strip()
                and re.fullmatch(r"[ء-ي]{2,}", prev.group(0))
                and prev.group(0) not in _AR_STOP
                and prev.group(0) not in _AR_NOT_BRAND
                and not _is_determiner(prev.group(0))
            ):
                start = prev.start()
        if i + 1 < len(words):  # an agreeing adjective ("للأعمال البحرية")
            nxt = words[i + 1]
            if not folded[end : nxt.start()].strip() and nxt.group(0).startswith("ال") and nxt.group(0) not in _AR_STOP:
                end = nxt.end()
        spans.append(Span(start, end, "ORG", "rule", 0.6))
    return spans


def detect_arabic_org_heads(text: str, max_words: int = 3) -> list[Span]:
    """Mark ``<head noun> + up to 3 words`` as an organisation, stopping at a stop word or
    punctuation. Over-masks some generic phrases; the trade-off favours recall (§L EXP-1)."""
    folded = fold(text)
    spans = []
    words = list(_AR_WORD.finditer(folded))
    for i, w in enumerate(words):
        if w.group(0) not in _AR_HEADS:
            continue
        if i > 0 and _is_determiner(words[i - 1].group(0)) and not folded[words[i - 1].end() : w.start()].strip():
            continue
        end = w.end()
        taken = 0
        for nxt in words[i + 1 :]:
            gap = folded[end : nxt.start()]
            if gap.strip() or taken >= max_words or nxt.group(0) in _AR_STOP:
                break
            end, taken = nxt.end(), taken + 1
        if taken:
            spans.append(Span(w.start(), end, "ORG", "rule", 0.6))
    return spans
