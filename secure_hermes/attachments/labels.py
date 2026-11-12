"""Map document sensitivity labels to classification levels (architecture §D step 1).

Labels can only raise a level. A label GUID listed in policy wins; otherwise the label's name
decides (English or Arabic); an unknown label is treated as Confidential, the DoH default.
"""

from __future__ import annotations

from ..levels import Level

_NAME_RULES: list[tuple[tuple[str, ...], Level]] = [
    (("top secret", "secret", "سري للغاية"), Level.SECRET),
    (("highly confidential", "sensitive", "restricted", "حساس", "مقيد"), Level.SENSITIVE),
    (("confidential", "internal", "general", "private", "سري", "داخلي"), Level.CONFIDENTIAL),
    (("public", "open", "unclassified", "عام", "مفتوح"), Level.OPEN),
]


def level_for_label(guid: str | None, name: str | None, guid_map: dict[str, Level]) -> Level:
    """Level for a sensitivity label: a GUID in ``guid_map`` wins, else words in the label's name.

    Names are matched in English and Arabic, most severe level first; an unknown label is Confidential.
    """
    if guid and guid.lower() in guid_map:
        return guid_map[guid.lower()]
    lowered = (name or "").strip().lower()
    for words, level in _NAME_RULES:
        if any(w in lowered for w in words):
            return level
    return Level.CONFIDENTIAL  # unknown label: Confidential (architecture §D step 1)
