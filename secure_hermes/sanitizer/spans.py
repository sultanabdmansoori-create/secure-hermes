"""Span model and overlap resolution."""

from __future__ import annotations

from dataclasses import dataclass

# Typed token vocabulary (ADR-2). Kept small and ASCII: EXP-1 showed ASCII tokens survive model
# answers exactly, while Unicode brackets were altered in 6% of Arabic answers.
SPAN_TYPES = ("PERSON", "ORG", "LOC", "CODENAME", "ID", "IBAN", "TRN", "CONTACT", "AMOUNT", "DATE", "ENCODED")

# Lower rank wins a tie: deterministic sources beat statistical ones.
SOURCE_RANK = {"rule": 0, "label": 0, "dict": 1, "session": 1, "strict": 1, "ner": 2, "llm": 3, "guard": 4}


@dataclass(frozen=True)
class Span:
    """A detected value at ``text[start:end]``: its type, the detector that found it and its score."""

    start: int
    end: int
    type: str
    source: str
    score: float = 1.0

    @property
    def length(self) -> int:
        """Number of characters the span covers."""
        return self.end - self.start


def merge(spans: list[Span]) -> list[Span]:
    """Resolve overlaps: the longest span wins, then the more deterministic source.

    Taking the union of every detector first and resolving afterwards favours recall, which is
    the right direction for a privacy filter (architecture §D step 3).
    """
    keep: list[Span] = []
    ordered = sorted(spans, key=lambda s: (-s.length, SOURCE_RANK.get(s.source, 9), s.start))
    for s in ordered:
        if s.length <= 0:
            continue
        if all(s.end <= k.start or s.start >= k.end for k in keep):
            keep.append(s)
    return sorted(keep, key=lambda s: s.start)
