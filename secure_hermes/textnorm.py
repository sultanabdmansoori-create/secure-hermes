"""Text normalisation shared by detection, the egress guard and restoration.

Two forms are used:

* ``fold`` is a 1:1 character mapping, so offsets found in the folded text are valid in the
  original. Detection runs on it so rules see Arabic-Indic digits and Arabic letter variants in
  canonical form.
* ``norm`` is a comparison form (NFKC, folded, diacritics removed, case-folded, whitespace
  collapsed). It is not offset-preserving and is only used to compare values, e.g. in the
  egress guard's vault match.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import unicodedata

_DIGIT_FOLD = {
    **{c: str(i) for i, c in enumerate("٠١٢٣٤٥٦٧٨٩")},  # Arabic-Indic
    **{c: str(i) for i, c in enumerate("۰۱۲۳۴۵۶۷۸۹")},  # Extended Arabic-Indic (Persian/Urdu)
}
_LETTER_FOLD = {"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "٬": ",", "٫": "."}
# Fullwidth ASCII (U+FF01-FF5E) and the ideographic space: "７８４-１９９０-…" is an Emirates ID and
# "ｈｅｓｓａ＠…" an e-mail address. One character each way, so offsets stay valid (adversarial test,
# 2026-11-12: a fullwidth e-mail address reached the cloud model).
_WIDTH_FOLD = {**{chr(0xFF01 + i): chr(0x21 + i) for i in range(94)}, "\u3000": " "}
_FOLD_TABLE = str.maketrans({**_DIGIT_FOLD, **_LETTER_FOLD, **_WIDTH_FOLD})

# Characters that render as nothing: zero-width space, joiners, soft hyphen, word joiner, BOM and
# direction marks. Inside a value they hide it from every pattern ("784-1990\u200b-7654321-3").
INVISIBLE = re.compile("[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")

# Arabic diacritics (harakat) and tatweel carry no identity information.
_ARABIC_MARKS = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_WS = re.compile(r"\s+")


_JSON_ESCAPE = re.compile(r'\\(?:[nrtbf"/\\]|u[0-9a-fA-F]{4})')


def blank_escapes(text: str) -> str:
    """Offset-preserving view with JSON escapes (``\\n``, ``\\"``, ``\\uXXXX``) replaced by spaces.

    Hermes returns tool results as JSON, so a line that starts with a name reads ``…\\nAisha Al
    Suwaidi``: the escape's "n" glued to the name defeated every word boundary, and the name, an
    IBAN or an Emirates ID at the start of a line left unmasked (stress test, 2026-11-09). Every
    detector and the egress guard look at this view; offsets are those of the original text.
    """
    return _JSON_ESCAPE.sub(lambda m: " " * len(m.group(0)), text)


def fold(text: str) -> str:
    """Offset-preserving fold: Arabic-Indic and fullwidth digits and letters to ASCII, Arabic letter
    variants unified."""
    return text.translate(_FOLD_TABLE)


def without_invisible(text: str) -> tuple[str, list[int] | None]:
    """``text`` with invisible characters removed, and for each kept character its offset in
    ``text`` (``None`` when there was nothing to remove), so spans found in the compact text can be
    mapped back."""
    if not INVISIBLE.search(text):
        return text, None
    keep = [i for i, ch in enumerate(text) if not INVISIBLE.match(ch)]
    return "".join(text[i] for i in keep), keep


def fold_ci(text: str) -> str:
    """Offset-preserving, case-insensitive fold.

    ``str.casefold`` can change length for a few characters (e.g. German sharp s), so this
    lower-cases per character and keeps the original character when lower-casing would change
    the length. That keeps offsets valid for dictionary and session-term search.
    """
    out = []
    for ch in fold(text):
        low = ch.lower()
        out.append(low if len(low) == 1 else ch)
    return "".join(out)


def norm(text: str) -> str:
    """Comparison form, not offset-preserving."""
    text = unicodedata.normalize("NFKC", INVISIBLE.sub("", text))
    text = _ARABIC_MARKS.sub("", fold(text))
    return _WS.sub(" ", text).casefold().strip()


def digits_only(text: str) -> str:
    """All ASCII digits in ``text`` after folding, in order."""
    return re.sub(r"\D", "", fold(text))


_B64 = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{16,}={0,2}(?![A-Za-z0-9+/=])")


def find_base64(text: str) -> list[tuple[int, int, str]]:
    """Find base64 blobs that decode to printable UTF-8 text.

    Returns ``(start, end, decoded)`` for each blob. Used to catch values smuggled through
    encoding, both before detection and again in the egress guard.
    """
    found = []
    for m in _B64.finditer(text):
        blob = m.group(0)
        try:
            raw = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True)
            decoded = raw.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        printable = sum(ch.isprintable() or ch.isspace() for ch in decoded)
        if decoded and printable / len(decoded) > 0.95:
            found.append((m.start(), m.end(), decoded))
    return found


def estimate_tokens(text: str) -> int:
    """Conservative token estimate (about 3 characters per token, Arabic included).

    Used only for the per-call input cap, where over-estimating is the safe direction.
    """
    return (len(text) + 2) // 3


def _no_constants(name: str) -> float:
    raise ValueError(f"{name} is not JSON")


def strict_json(raw: bytes, *, allow_nan: bool = True) -> object:
    """A request body parsed as JSON, refusing what ``json.loads`` accepts but cannot be sent on.

    Raises ValueError if the body is not JSON, is not valid Unicode (half of a surrogate pair,
    as bytes or as a ``\\uD800``-``\\uDFFF`` escape: a UnicodeError, which is a ValueError) or,
    with ``allow_nan`` off, holds NaN or Infinity; RecursionError if it is nested too deep.
    """
    text = raw.decode(json.detect_encoding(raw))  # strict; json.loads(bytes) lets a surrogate's bytes through
    body = json.loads(text, parse_constant=None if allow_nan else _no_constants)
    if "\\ud" in text.lower():  # valid only as half of a pair: the body must still encode
        json.dumps(body, ensure_ascii=False).encode("utf-8")
    return body
