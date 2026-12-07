"""Egress guard (architecture §D step 6): the last check before anything leaves.

Two independent stages, so one bug cannot silence both:

1. **Vault match** (gateway side): every original value in the session vault is searched for
   in the outbound text: exact (case/letter-variant folded), whitespace/diacritic-normalised,
   digits-only for identifiers, and inside decodable base64 blobs.
2. **Rescan** (egress side, *no vault access*): rules and dictionaries run again over the
   payload with tokens blanked out; at Confidential and above GLiNER runs too.

A hit with known offsets can be re-masked once; a hit that cannot be located (e.g. found only
after normalisation) sends the turn to the local-only lane.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from .levels import Level
from .masking import RANK_TAG_RE, TOKEN_LIKE_RE, TOKEN_RE
from .policy import Policy
from .sanitizer.dictionary import Allowlist, Dictionary
from .sanitizer.pipeline import plausible_span
from .sanitizer.rules import detect_rules
from .sanitizer.spans import Span
from .textnorm import blank_escapes, digits_only, find_base64, fold_ci, norm
from .vault import SessionVault

_ID_TYPES = {"ID", "IBAN", "TRN", "CONTACT"}
_UNICODE_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")
_NUMBER_RUN = re.compile(r"\d(?:[ ./_-]?\d)*")


@dataclass(frozen=True)
class GuardHit:
    """A value found in outbound text: its segment, its span if locatable, the stage and the type."""

    segment: int
    span: Span | None  # None when the hit cannot be located (only seen after normalisation)
    stage: str  # "vault" or "rescan"
    span_type: str


def _blank_tokens(text: str) -> str:
    """Replace tokens and rank tags with spaces of equal length (offsets preserved)."""
    text = TOKEN_RE.sub(lambda m: " " * len(m.group(0)), text)
    return RANK_TAG_RE.sub(lambda m: " " * len(m.group(0)), text)


def _bounded_find(haystack: str, needle: str) -> list[tuple[int, int]]:
    if not needle:
        return []
    pattern = re.compile(rf"(?<!\w){re.escape(needle)}(?!\w)")
    return [(m.start(), m.end()) for m in pattern.finditer(haystack)]


class EgressGuard:
    """The last check before egress: a vault match (needs the vault) and a rescan (does not)."""

    def __init__(self, policy: Policy, dictionary: Dictionary, allowlist: Allowlist, ner, ner_threshold: float = 0.5):
        self.ner_threshold = ner_threshold
        self.policy = policy
        self.dictionary = dictionary
        self.allowlist = allowlist
        self.ner = ner

    def scan(self, texts: list[str], vault: SessionVault, level: Level) -> list[GuardHit]:
        """Run both stages over the outbound texts and return every hit; an empty list means clean."""
        hits = self.vault_match(texts, vault)
        hits += self.rescan(texts, level, exempt=vault.authored)
        return hits

    # ---------------------------------------------------------------- stage 1

    def vault_match(self, texts: list[str], vault: SessionVault) -> list[GuardHit]:
        """Stage 1: search ``texts`` for every vault original of at least three normalised characters.

        Case-folded whole-word matches come back with their offsets. A value found only after
        normalisation, by an identifier's digits inside a number, in decoded base64 or in JSON
        unicode escapes comes back with ``span=None``: it cannot be re-masked in place.

        Tokens and rank tags are blanked first: no original is ever inside one, and a vault that
        somehow holds a token's text ("PERSON_1") must not match the gateway's own tokens (ADR-32).
        """
        values = [
            (ty, orig)
            for _, ty, orig in vault.items()
            if len(norm(orig)) >= 3 and not TOKEN_LIKE_RE.fullmatch(orig.strip(" []"))
        ]
        hits: list[GuardHit] = []
        for i, text in enumerate(texts):
            if not text:
                continue
            view = blank_escapes(_blank_tokens(text))  # a JSON escape is a word boundary, not part of a word
            folded, normed = fold_ci(view), norm(view)
            # Digits per number-like run ("784 1990 1234567 6", "AE07-0331…"), not of the whole text:
            # joined across the text, a short ID's digits ("e2e 841138" -> 2841138) turned up wherever a
            # "2" preceded "841138", and two such false hits tripped the kill switch (e2e, 2026-11-09).
            runs = [digits_only(m.group(0)) for m in _NUMBER_RUN.finditer(view)]
            decoded = " ".join(norm(d) for _, _, d in find_base64(text))
            if "\\u" in text:  # a value hidden in JSON \\uXXXX escapes: found, but not locatable
                decoded += " " + norm(_UNICODE_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text))
            for span_type, original in values:
                located = _bounded_find(folded, fold_ci(original))
                if located:
                    hits += [GuardHit(i, Span(a, b, span_type, "guard"), "vault", span_type) for a, b in located]
                    continue
                n = norm(original)
                d = digits_only(original)
                if (
                    _bounded_find(normed, n)
                    or (decoded and n in decoded)
                    or (span_type in _ID_TYPES and len(d) >= 7 and any(d in r for r in runs))
                ):
                    hits.append(GuardHit(i, None, "vault", span_type))
        return hits

    # ---------------------------------------------------------------- stage 2

    def rescan(self, texts: list[str], level: Level, exempt: Callable[[str], bool] | None = None) -> list[GuardHit]:
        """Rules and dictionaries over the payload (tokens blanked), plus NER at Confidential+.

        NER proposals pass the sanitizer's plausibility filter, and ``exempt`` (the session's
        record of what the cloud model wrote itself) drops words the model already knows; rule
        and dictionary hits are never exempted (ADR-23). Without both, the guard re-masked the
        header of a file the model had just written, and the model rewrote it again.
        """
        floored = {t for t, lv in self.policy.current().rule_floors.items() if lv > Level.OPEN}
        hits: list[GuardHit] = []
        for i, text in enumerate(texts):
            if not text:
                continue
            text = blank_escapes(text)
            blank = _blank_tokens(text)
            spans = detect_rules(blank) + self.dictionary.detect(blank)
            if level >= Level.CONFIDENTIAL:
                # NER sees the tokens in place: blanking them made GLiNER label the surrounding
                # words ("Director of Procurement") as entities on 96/96 EXP-1 items; with tokens
                # kept and a 0.5 threshold it flagged 0/96 (docs/DECISIONS.md ADR-12).
                tokens = [(m.start(), m.end()) for m in TOKEN_RE.finditer(text)]
                spans += [
                    s
                    for s in self.ner(text, threshold=self.ner_threshold)
                    if all(s.end <= a or s.start >= b for a, b in tokens)
                    and not self.allowlist.allows(text[s.start : s.end])
                    and plausible_span(text[s.start : s.end], s.type)
                    and not (exempt and exempt(text[s.start : s.end]))
                ]
            else:
                # Open turns are not masked; only the types that would have raised the level count.
                spans = [s for s in spans if s.type in floored]
            hits += [GuardHit(i, Span(s.start, s.end, s.type, "guard", s.score), "rescan", s.type) for s in spans]
        return hits
