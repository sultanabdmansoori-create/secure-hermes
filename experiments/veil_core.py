"""Prototype of the VEIL core used by the validation experiments.

detect()   spans from rules, the organisation dictionary, GLiNER and (optionally) the local LLM
mask()     surrogate text + an AES-256-GCM vault, session-consistent (same value -> same surrogate)
restore()  deterministic re-injection; unknown or foreign tokens are reported, never guessed

Production splits this into veil-sanitizer / veil-restorer, adds Presidio orchestration, image
redaction, vLLM-served contextual detection and a Valkey-backed vault with OpenBao-wrapped keys.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# 1:1 character folds keep offsets stable while letting rules see Arabic-Indic digits and
# common Arabic letter variants as their canonical forms.
_FOLD = str.maketrans({**{c: str(i) for i, c in enumerate("٠١٢٣٤٥٦٧٨٩")},
                       **{c: str(i) for i, c in enumerate("۰۱۲۳۴۵۶۷۸۹")},
                       "أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "٬": ",", "٫": "."})


def fold(text: str) -> str:
    return text.translate(_FOLD)


def norm(text: str) -> str:
    """Comparison form for scoring and leak checks (not offset-preserving)."""
    return re.sub(r"\s+", " ", fold(text)).casefold().strip()


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    type: str
    source: str


_MONTHS = fold("January February March April May June July August September October November December "
               "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر").split()
RULES: list[tuple[str, re.Pattern]] = [
    ("ID", re.compile(r"\b784[-\s]?\d{4}[-\s]?\d{7}[-\s]?\d\b")),
    ("IBAN", re.compile(r"\bAE\d{2}\s?(?:\d{4}\s?){4}\d{3}\b")),
    ("CONTACT", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("CONTACT", re.compile(r"(?:\+|00)971[\s-]?\d{1,2}[\s-]?\d{3}[\s-]?\d{4}\b")),
    ("AMOUNT", re.compile(r"(?:AED|Dhs?)\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:million|billion|bn|m)\b)?", re.I)),
    ("AMOUNT", re.compile(r"\d[\d,]*(?:\.\d+)?\s?(?:مليون\s|مليار\s)?درهم")),
    ("DATE", re.compile(r"\b\d{1,2}\s(?:" + "|".join(_MONTHS) + r")\s\d{4}\b", re.I)),
]
SOURCE_RANK = {"rule": 0, "dict": 1, "ner": 2, "llm": 3}


def detect_rules(text: str) -> list[Span]:
    f = fold(text)
    return [Span(m.start(), m.end(), t, "rule") for t, rx in RULES for m in rx.finditer(f)]


def detect_dictionary(text: str, dictionary: dict[str, list[str]]) -> list[Span]:
    f = fold(text).casefold()
    out = []
    for t, terms in dictionary.items():
        for term in terms:
            for m in re.finditer(re.escape(fold(term).casefold()), f):
                out.append(Span(m.start(), m.end(), t, "dict"))
    return out


class NerDetector:
    """GLiNER zero-shot NER (multilingual PII checkpoint)."""
    LABELS = {"person": "PERSON", "organization": "ORG", "location": "LOC"}

    def __init__(self, model_id: str, threshold: float = 0.4, device: str = "cpu"):
        from gliner import GLiNER
        self.model = GLiNER.from_pretrained(model_id).to(device)
        self.threshold = threshold

    def __call__(self, text: str) -> list[Span]:
        ents = self.model.predict_entities(text, list(self.LABELS), threshold=self.threshold)
        return [Span(e["start"], e["end"], self.LABELS[e["label"]], "ner") for e in ents]


LLM_TYPES = ["PERSON", "ORG", "LOC", "CODENAME", "ID", "IBAN", "CONTACT", "AMOUNT", "DATE"]
LLM_SCHEMA = {"type": "object", "properties": {"spans": {"type": "array", "items": {
    "type": "object", "properties": {"text": {"type": "string"}, "type": {"enum": LLM_TYPES}},
    "required": ["text", "type"]}}}, "required": ["spans"]}
LLM_SYSTEM = ("You find confidential information in government text for a redaction system. "
              "Reply with JSON only.")


def llm_prompt(text: str, found: list[str]) -> str:
    return (f"TEXT:\n<<<\n{text}\n>>>\n\nAlready redacted: {json.dumps(found, ensure_ascii=False)}\n\n"
            "List every OTHER span that names or identifies a person, organisation, place, project or "
            "operation, or that is an ID, account number, phone, e-mail, money amount or date. Copy each "
            "span exactly as it appears in TEXT. If there are none, return an empty list.")


class LlmDetector:
    """Contextual pass on the local model (llama-server / vLLM, OpenAI-compatible, JSON-schema output)."""

    def __init__(self, base_url: str, model: str = "local", timeout: float = 120.0):
        self.client = httpx.Client(base_url=base_url, timeout=timeout)
        self.model = model

    def __call__(self, text: str, already: list[Span]) -> list[Span]:
        found = sorted({text[s.start:s.end] for s in already})
        body = {"model": self.model, "temperature": 0, "max_tokens": 400, "seed": 7,
                "chat_template_kwargs": {"enable_thinking": False},
                "messages": [{"role": "system", "content": LLM_SYSTEM},
                             {"role": "user", "content": llm_prompt(text, found)}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "spans", "schema": LLM_SCHEMA}}}
        r = self.client.post("/v1/chat/completions", json=body)
        r.raise_for_status()
        try:
            spans = json.loads(r.json()["choices"][0]["message"]["content"]).get("spans", [])
        except (json.JSONDecodeError, KeyError):
            return []                                     # fail closed upstream: caller sees no extra spans
        f = fold(text).casefold()
        out = []
        for s in spans:
            needle = fold(s.get("text", "")).casefold().strip()
            if len(needle) < 2:
                continue
            for m in re.finditer(re.escape(needle), f):
                out.append(Span(m.start(), m.end(), s.get("type", "ORG"), "llm"))
        return out


def merge(spans: list[Span]) -> list[Span]:
    """Resolve overlaps: longest span wins, then the more deterministic source."""
    keep: list[Span] = []
    for s in sorted(spans, key=lambda s: (-(s.end - s.start), SOURCE_RANK[s.source], s.start)):
        if all(s.end <= k.start or s.start >= k.end for k in keep):
            keep.append(s)
    return sorted(keep, key=lambda s: s.start)


# ---------------------------------------------------------------- surrogates + vault

class Vault:
    """Session-scoped surrogate map. Originals are AES-256-GCM encrypted with the session id as
    associated data, so a token copied from another session cannot be decrypted here."""

    def __init__(self, session_id: str, key: bytes | None = None):
        self.session_id = session_id.encode()
        self._aes = AESGCM(key or AESGCM.generate_key(bit_length=256))
        self._by_value: dict[tuple[str, str], str] = {}
        self._sealed: dict[str, tuple[bytes, bytes]] = {}
        self._types: dict[str, str] = {}
        self._counters: dict[str, int] = {}

    def put(self, type_: str, original: str, make) -> str:
        key = (type_, norm(original))
        if key in self._by_value:
            return self._by_value[key]
        n = self._counters[type_] = self._counters.get(type_, 0) + 1
        sur = make(type_, n, original)
        nonce = os.urandom(12)
        self._sealed[sur] = (nonce, self._aes.encrypt(nonce, original.encode(), self.session_id))
        self._by_value[key] = sur
        self._types[sur] = type_
        return sur

    def reveal(self, surrogate: str) -> str:
        nonce, ct = self._sealed[surrogate]
        return self._aes.decrypt(nonce, ct, self.session_id).decode()

    def surrogates(self) -> list[str]:
        return list(self._sealed)

    def type_of(self, surrogate: str) -> str:
        return self._types[surrogate]


TOKEN_STYLES = {"tok": ("[", "]"), "uni": ("⟦", "⟧")}


def token_maker(style: str):
    left, right = TOKEN_STYLES[style]
    return lambda t, n, _orig: f"{left}{t}_{n}{right}"


def mask(text: str, spans: list[Span], vault: Vault, make) -> str:
    out, pos = [], 0
    for s in spans:
        out.append(text[pos:s.start])
        out.append(vault.put(s.type, text[s.start:s.end], make))
        pos = s.end
    out.append(text[pos:])
    return "".join(out)


def amount_value(s: str) -> float | None:
    digits = re.sub(r"[^\d.]", "", fold(s).replace(",", ""))
    try:
        return float(digits)
    except ValueError:
        return None


def relation_hints(vault: Vault) -> list[str]:
    """Order facts computed locally from the real values; reveals ranks, not values."""
    amts = [(amount_value(vault.reveal(s)), s) for s in vault.surrogates() if vault.type_of(s) == "AMOUNT"]
    amts = sorted((v, s) for v, s in amts if v is not None)
    return [" < ".join(s for _, s in amts)] if len(amts) > 1 else []


TOLERANT = re.compile(r"[\[⟦<«(]?\s*\b(PERSON|ORG|LOC|CODENAME|ID|IBAN|CONTACT|AMOUNT|DATE)[ _-]?(\d{1,3})\b\s*[\]⟧>»)]?")


def restore_tokens(output: str, vault: Vault, style: str) -> tuple[str, dict]:
    left, right = TOKEN_STYLES[style]
    stats = {"exact": 0, "repaired": 0, "unknown": 0}

    def sub(m: re.Match) -> str:
        sur = f"{left}{m.group(1)}_{m.group(2)}{right}"
        if sur not in vault.surrogates():
            stats["unknown"] += 1
            return f"[UNVERIFIED:{m.group(0).strip()}]"   # shown to the user as withheld, never guessed
        stats["exact" if m.group(0).strip() == sur else "repaired"] += 1
        return vault.reveal(sur)

    restored = TOLERANT.sub(sub, output)
    return restored, stats


def restore_values(output: str, vault: Vault) -> tuple[str, dict]:
    """Restoration for realistic surrogates: exact string replacement, longest first."""
    restored = output
    for sur in sorted(vault.surrogates(), key=len, reverse=True):
        restored = restored.replace(sur, vault.reveal(sur))
    originals = " ".join(norm(vault.reveal(s)) for s in vault.surrogates())
    fragments = {w for s in vault.surrogates() for w in norm(s).split() if len(w) >= 4 and w not in originals}
    left = [w for w in fragments if w in norm(restored)]
    return restored, {"unrestored_fragments": len(left)}


def timed(fn, *a, **kw):
    t0 = time.perf_counter()
    out = fn(*a, **kw)
    return out, (time.perf_counter() - t0) * 1000
