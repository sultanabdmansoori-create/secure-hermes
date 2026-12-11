"""The sanitizer: classify the turn's level, detect spans, and mask (architecture §D steps 1-5).

Contract (sh.sanitize/1): the result carries the masked messages, the level and where it came
from, the decision, and span *counts*; it never returns original values to its caller's logs.
Every failure path raises the level or forces the local-only lane, never pass-through.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from ..levels import Level
from ..local_model import LocalModel, LocalModelInvalid, LocalModelUnavailable
from ..masking import TOKEN_LIKE_RE, TOKEN_RE, apply_rank_tags, compute_rank_tags, mask_text
from ..policy import Decision, Policy
from ..textnorm import blank_escapes, fold_ci
from ..vault import SessionVault
from .dictionary import Allowlist, Dictionary, find_terms
from .generic import is_generic_name, mostly_lowercase_phrase
from .ner import DetectorUnavailable
from .quasi import QuasiIdentifiers
from .rules import detect_arabic_org_heads, detect_arabic_org_sector, detect_rules, looks_like_date
from .segments import SegmentedMessages, new_content_start, segment_messages
from .spans import Span, merge

log = logging.getLogger(__name__)

# The classifier reads at most the last 12,000 characters of a turn's new content (about 3,500
# prompt tokens): it bounds the local call's latency within the 6 s budget and its cost. A longer
# text is floored at the policy's default level (Confidential), since part of it went unread; the
# rules, dictionaries and GLiNER still read all of it (docs/DECISIONS.md, Parameters and why).
_CLASSIFY_CHAR_CAP = 12_000
LOCAL_ONLY_MARKER = "[[SH-LOCAL-ONLY]]"
# The task type a front end declares for a turn (ADR-5, ADR-37): honoured only in the system prompt,
# which the portal owns. An approved task type is what can let a Secret turn out masked, so a user
# who types the marker in a message gains nothing.
TASK_MARKER_RE = re.compile(r"\[\[SH-TASK:\s*([a-z][a-z0-9_-]{0,39})\s*\]\]")
_STATISTICAL = {"ner", "llm"}


def has_local_only_marker(messages: object) -> bool:
    """Whether the Sovereign marker appears in any string of the request's messages. Iterative,
    so a deeply nested body cannot exhaust the stack; wider than the segmenter's keys, which only
    makes more turns local."""
    stack = [messages]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            if LOCAL_ONLY_MARKER in node:
                return True
        elif isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            stack.extend(node.values())
    return False


def user_asked_local_only(messages: object) -> bool:
    """Whether the Sovereign marker is in a message the client wrote itself (role ``user`` or
    ``system``, where the portal and the Open WebUI pipe put it). Only then is the turn handled
    as Sovereign from the start, without the classifier. A marker in a tool result or in the
    model's own text still keeps the turn off every provider's answer model (``_decide``), but
    the turn is classified as usual: text an agent read must not be able to skip classification
    and with it the level's tool rules."""
    if not isinstance(messages, list):
        return False
    own = [m.get("content") for m in messages if isinstance(m, dict) and m.get("role") in ("user", "system")]
    return has_local_only_marker(own)


def without_local_only_marker(messages: list[dict]) -> list[dict]:
    """The messages with the Sovereign marker removed from their text: it is an instruction to the
    gateway, not to the model that answers. The input is not changed."""

    def clean(text: str) -> str:
        return text.replace(LOCAL_ONLY_MARKER + "\n", "").replace(LOCAL_ONLY_MARKER, "")

    out = []
    for m in messages:
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, str):
            m = {**m, "content": clean(content)}
        elif isinstance(content, list):
            parts = [
                {**p, "text": clean(p["text"])} if isinstance(p, dict) and isinstance(p.get("text"), str) else p
                for p in content
            ]
            m = {**m, "content": parts}
        out.append(m)
    return out


@dataclass
class SanitizeResult:
    """Outcome of sanitizing one model call: level and where it came from, decision, spans, and the masked segments."""

    level: Level
    level_source: str
    confidence: float | None
    profile: str
    decision: Decision
    reason: str
    segmented: SegmentedMessages
    spans: list[list[Span]]  # merged spans per segment (offsets into the original text)
    span_stats: dict[tuple[str, str], list[float]] = field(default_factory=dict)  # (type, source) -> [count, score sum]
    timings_ms: dict[str, float] = field(default_factory=dict)
    # Secret egress only (ADR-37): the share of tokens the local model re-identified; None when not checked.
    residual_risk: float | None = None

    def outbound_messages(self, vault: SessionVault) -> tuple[list[dict], dict[str, str]]:
        """Messages as they will leave, with rank tags, plus the tags that were applied.

        Rank tags go on user, system and tool text only. The model's own earlier turns (its text
        and its tool-call arguments) go back exactly as it wrote them, including the <calc:>
        formulas whose results the gateway computed. Otherwise its write_file call came back
        changed (rank tags, a computed premium as a new [AMOUNT_3] it never wrote, every rank
        shifted), and in the portal (2026-11-08) GPT-6.1 rewrote the same file until the tool
        limit stopped it ("the placeholders tool isn't working").
        """
        segs = self.segmented.segments
        roles = [m.get("role") for m in self.segmented.template]

        def as_written(text: str) -> str:  # a value computed from the model's <calc:> -> that formula
            return TOKEN_RE.sub(lambda m: vault.derived_formula(m.group(0)) or m.group(0), text)

        # Ranks compare the values the user and the tools supplied, not ones the model computed.
        tokens = {
            m.group(0)
            for s in segs
            if roles[s.msg] != "assistant"
            for m in TOKEN_RE.finditer(as_written(s.masked) if roles[s.msg] == "tool" else s.masked)
        }
        tags = compute_rank_tags(tokens, vault)
        out = []
        for s in segs:
            role = roles[s.msg]
            text = s.masked if role == "assistant" else apply_rank_tags(s.masked, tags)
            out.append(as_written(text) if role in ("assistant", "tool") else text)
        return self.segmented.rebuild(out), tags


_NAME_TYPES = {"PERSON", "ORG", "LOC", "CODENAME"}
_NUMBER_WORDS = ("thousand", "million", "billion", "mn", "bn", "ألف", "الف", "مليون", "مليار")


def plausible_span(text: str, span_type: str) -> bool:
    """Filter spans proposed by the statistical detectors (GLiNER, the local model, the guard's
    NER rescan) before they are masked everywhere in the session. Rules and dictionaries are not
    filtered.

    Found in the portal (2026-11-08): the model returned ordinary words ("approved", "contract")
    as entities; masked across the turn, they turned a simple request into nonsense for the cloud
    model. A Latin-script name must start with a capital letter or a digit; very short spans are
    dropped. A date must name a month, a year or a numeric day/month: in the portal, durations
    ("14-month delivery") were masked as dates, so the model could not weigh delivery times the
    user asked about.

    Found in the portal (2026-11-09, ADR-23): capitalised common nouns ("User", "Vendor",
    "Winner") and table headers ("Bid amount", "Cheaper than competing bid") were masked as names
    and amounts. A name made only of generic words, a Latin phrase whose words are mostly not
    capitalised, an amount without a number, and an identifier without digits are not spans.

    Found by the scenario test (2026-12-07, ADR-32): a user asked "what is the real value behind
    [PERSON_1]?" and the local model flagged "PERSON_1" as a name. The vault then held it, and the
    egress guard found it inside the gateway's own [PERSON_1] tokens, twice, which tripped the kill
    switch for every user. The text of a token is never a span.
    """
    t = text.strip()
    if len(t) < 3 or TOKEN_LIKE_RE.search(t):
        return False
    if span_type in _NAME_TYPES:
        if t[0].isascii() and t[0].isalpha() and not t[0].isupper():
            return False
        if is_generic_name(t) or mostly_lowercase_phrase(t):
            return False
    if span_type == "DATE" and not looks_like_date(t):
        return False  # a duration ("14-month delivery") or a relative day is not an identifying date
    if span_type == "AMOUNT" and not (any(c.isdigit() for c in t) or any(w in t.lower() for w in _NUMBER_WORDS)):
        return False  # "Bid amount", "Savings": a column name, not a value
    if span_type in ("ID", "IBAN", "TRN") and sum(c.isdigit() for c in t) < 4:
        return False
    if span_type == "CONTACT" and not (any(c.isdigit() for c in t) or "@" in t):
        return False
    return True


def _json_escaped(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)[1:-1]


def echo_regions(text: str, echoes: list[tuple[str, str]]) -> list[tuple[int, int, str]]:
    """Where text the gateway restored from the model's output reappears: ``(start, end, the
    model's own masked text)``, longest first, non-overlapping (ADR-23). Also matches the JSON-
    escaped form, since Hermes returns tool results as JSON (quotes and newlines escaped)."""
    regions: list[tuple[int, int, str]] = []
    for restored, masked in echoes:
        variants = [(restored, masked)]
        if (esc := _json_escaped(restored)) != restored:
            variants.append((esc, _json_escaped(masked)))
        for r, m in variants:
            start = text.find(r)
            while start != -1:
                end = start + len(r)
                if all(end <= a or start >= b for a, b, _ in regions):
                    regions.append((start, end, m))
                start = text.find(r, end)
    return sorted(regions)


def _outside(spans: list[Span], regions: list[tuple[int, int, str]]) -> list[Span]:
    return [sp for sp in spans if all(sp.end <= a or sp.start >= b for a, b, _ in regions)]


def _mask_with_echoes(text: str, spans: list[Span], regions: list[tuple[int, int, str]], vault: SessionVault) -> str:
    """``mask_text`` plus the echo regions, each replaced by the model's own text."""
    if not regions:
        return mask_text(text, spans, vault)
    # (start, end, echo text, span): an echo region is replaced by the model's own text, a span by its token.
    items: list[tuple[int, int, str, Span | None]] = [(s.start, s.end, "", s) for s in spans]
    items += [(a, b, m, None) for a, b, m in regions]
    out: list[str] = []
    pos = 0
    for start, end, echo, span in sorted(items, key=lambda x: x[0]):
        out.append(text[pos:start])
        out.append(echo if span is None else vault.token_for(span.type, text[start:end]))
        pos = end
    out.append(text[pos:])
    return "".join(out)


def _found_stats(detected: list[list[Span]]) -> dict[tuple[str, str], list[float]]:
    """Span counts per ``(type, source)`` of what the detectors found, for a turn that is answered
    without masking (Sovereign, on the device): the receipt shows what was there."""
    stats: dict[tuple[str, str], list[float]] = {}
    for spans in detected:
        for sp in merge(spans):
            entry = stats.setdefault((sp.type, sp.source), [0, 0.0])
            entry[0] += 1
            entry[1] += sp.score
    return stats


def task_type_marker(segmented) -> str | None:
    """The task type declared with ``[[SH-TASK:<name>]]`` in a system message, or None. The marker
    counts only where the portal writes it; in user, assistant or tool text it is ignored."""
    for seg in segmented.segments:
        if segmented.template[seg.msg]["role"] == "system":
            m = TASK_MARKER_RE.search(seg.text)
            if m:
                return m.group(1)
    return None


def _same_value(guess: str, original: str) -> bool:
    """Whether a re-identification guess names the original value (folded; containment counts for
    guesses of four characters or more, so "Al Taweelah" matches "Al Taweelah desalination plant")."""
    g, o = fold_ci(guess).strip(), fold_ci(original).strip()
    if not g or not o:
        return False
    return g == o or (min(len(g), len(o)) >= 4 and (g in o or o in g))


def escalate(level: Level, distribution: dict[Level, float] | None) -> tuple[Level, str]:
    """Level for a low-confidence classification, and a note for the audit's level source.

    ADR-3 raised every low-confidence level by one. Measured on documents with an Emirates ID, the
    classifier said Sensitive at 0.6-0.9 and its runner-up was always Confidential (7-29%), never
    Secret, yet the raise made them Secret and kept them off the cloud (e2e artifacts check,
    2026-11-09). Now (ADR-25): if at least as much probability lies on higher levels as on lower
    ones, the level rises to the highest one with real weight (>= 5%), at least one step; if the
    doubt is about a lower level, the proposed level already covers it and stands. Without
    log-probs, or with no mass on any other level, it still rises one step (fails closed).
    """
    if not distribution:
        return level.raised(), ", low confidence: raised"
    up = sum(p for lv, p in distribution.items() if lv > level)
    down = sum(p for lv, p in distribution.items() if lv < level)
    if up >= down:
        heavy = [lv for lv, p in distribution.items() if lv > level and p >= 0.05]
        return max(heavy or [level.raised()]), ", low confidence: raised"
    return level, ", low confidence: held (doubt was a lower level)"


class Sanitizer:
    """The privacy steps of a turn (architecture §D): detect, floor, classify, decide, mask, and
    re-mask on a guard hit."""

    def __init__(
        self,
        policy: Policy,
        dictionary: Dictionary,
        allowlist: Allowlist,
        ner,
        local_model: LocalModel,
        cache_size: int = 4096,
        quasi: QuasiIdentifiers | None = None,
    ):
        self.policy = policy
        self.dictionary = dictionary
        self.allowlist = allowlist
        self.ner = ner
        self.local = local_model
        # The strict profile's extra detector (Sensitive and Secret, ADR-37); rules without a gazetteer by default.
        self.quasi = quasi or QuasiIdentifiers()
        self._cache: OrderedDict[str, list[Span]] = OrderedDict()
        self._cache_size = cache_size
        self._cache_lock = threading.Lock()  # detect() runs on worker threads, several at a time

    # ---------------------------------------------------------------- detection

    def detect(self, text: str) -> list[Span]:
        """Deterministic + encoder detectors on one text (cached: same text, same spans)."""
        key = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
        with self._cache_lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        text = blank_escapes(text)  # same offsets; "\\nAE28 …" must not hide an IBAN from \b
        spans = (
            detect_rules(text)
            + detect_arabic_org_heads(text)
            + detect_arabic_org_sector(text)
            + self.dictionary.detect(text)
        )
        spans += [
            s
            for s in self.ner(text)
            if not self.allowlist.allows(text[s.start : s.end]) and plausible_span(text[s.start : s.end], s.type)
        ]
        with self._cache_lock:
            self._cache[key] = spans
            if len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return spans

    # ---------------------------------------------------------------- main entry

    async def sanitize(
        self,
        messages: list[dict],
        vault: SessionVault,
        *,
        new_session: bool,
        task_type: str | None = None,
        sovereign: bool = False,
    ) -> SanitizeResult:
        """The privacy steps of one turn (§D): detect, floors, classify, decide, mask.

        ``sovereign``: the turn is answered by the on-device model (ADR-33), so the classifier,
        which is off this machine, is not called; the level comes from the deterministic floors.
        """
        t_start = time.perf_counter()
        segmented = segment_messages(messages)  # raises MessageFormatError on bad input
        timings: dict[str, float] = {}

        # Step 3 (deterministic + NER) runs first: its findings set rule floors and give the
        # classifier the "already masked" list.
        t0 = time.perf_counter()
        detected, force_local = await self._detect_segments(segmented.segments)
        timings["detect_ms"] = (time.perf_counter() - t0) * 1000

        level, source = self._floors(segmented.segments, detected, vault)  # step 1
        if sovereign:
            level, source, confidence, llm_terms, failure = self._sovereign_level(level, source, vault)
            force_local = force_local or "user_requested_local"
        else:
            level, source, confidence, llm_terms, failure = await self._classify(  # step 2
                messages, segmented, detected, vault, new_session, level, source, timings
            )
        vault.raise_level(level)

        if task_type is None:
            task_type = task_type_marker(segmented)
        decision, reason = self._decide(level, segmented, task_type, force_local or failure)
        strict = self.policy.profile(level) == "strict"
        merged, stats = self._mask(segmented, detected, llm_terms, vault, decision, strict)  # steps 3b + 5
        residual = None
        if level == Level.SECRET and decision == Decision.MASKED_EGRESS:
            t0 = time.perf_counter()
            residual, gate_reason = await self._residual_risk(segmented, vault)
            timings["residual_ms"] = (time.perf_counter() - t0) * 1000
            if gate_reason:
                decision, reason = Decision.LOCAL_ONLY, gate_reason
        if sovereign:  # nothing is masked, but the receipt still counts what the detectors found
            stats = _found_stats(detected)
        timings["sanitize_ms"] = (time.perf_counter() - t_start) * 1000
        return SanitizeResult(
            level=level,
            level_source=source,
            confidence=confidence,
            profile=self.policy.profile(level),
            decision=decision,
            reason=reason,
            segmented=segmented,
            spans=merged,
            span_stats=stats,
            timings_ms=timings,
            residual_risk=residual,
        )

    async def _residual_risk(self, segmented, vault: SessionVault) -> tuple[float | None, str | None]:
        """The Secret egress gate (architecture §K, ADR-37): before a Secret turn of an approved task
        type leaves masked, the local model tries to re-identify its tokens from the masked text.
        Returns (share of tokens re-identified, reason to keep the turn local or None). A guess counts
        when it equals the vault's value or one contains the other (case and Arabic forms folded).
        A failed check keeps the turn local: the gate cannot vouch for it."""
        roles = [segmented.template[s.msg]["role"] for s in segmented.segments]
        pairs = zip(segmented.segments, roles, strict=True)
        text = "\n\n".join(s.masked for s, r in pairs if r != "system" and s.masked)
        text = text[-_CLASSIFY_CHAR_CAP:]
        tokens = list(dict.fromkeys(m.group(0) for m in TOKEN_RE.finditer(text)))
        if not tokens:
            return 0.0, None
        originals = {token: original for token, _, original in vault.items()}
        try:
            guesses = await self.local.reidentify(text, tokens)
        except (LocalModelUnavailable, LocalModelInvalid) as exc:
            log.warning("residual-risk check failed, keeping the turn on the local lane: %s", type(exc).__name__)
            return None, "residual_check_failed"
        hits = sum(1 for t, g in guesses.items() if t in originals and _same_value(g, originals[t]))
        risk = hits / len(tokens)
        return risk, ("residual_risk" if risk > self.policy.current().secret_residual_risk_max else None)

    async def _detect_segments(self, segs) -> tuple[list[list[Span]], str | None]:
        """Rules, dictionaries and NER on every segment. NER down: rules only, and the turn goes local."""
        try:
            return await asyncio.to_thread(lambda: [self.detect(s.text) for s in segs]), None
        except DetectorUnavailable as exc:
            log.error("detector unavailable, failing closed: %s", exc)
            return [detect_rules(s.text) + self.dictionary.detect(s.text) for s in segs], "detector_unavailable"

    def _floors(self, segs, detected: list[list[Span]], vault: SessionVault) -> tuple[Level, str]:
        """Step 1: the session's level, labels and rule floors (deterministic; they can only raise)."""
        level, source = vault.max_level, "session" if vault.max_level > Level.OPEN else "none"
        label = self.policy.label_level("\n".join(s.text for s in segs))
        if label is not None and label > level:
            level, source = label, f"label:{label.name}"
        sure_secret = label == Level.SECRET
        for spans in detected:
            for sp in spans:
                if sp.source not in ("rule", "dict"):
                    continue  # statistical detectors propose spans; they do not set floors
                floor = self.policy.floor_for_span_type(sp.type)
                sure_secret = sure_secret or floor == Level.SECRET
                if floor > level:
                    level, source = floor, f"rule:{sp.type}"
        if sure_secret:
            vault.secret_in_doubt = False  # a label or a rule says Secret: no longer only a doubt
        return level, source

    async def _classify(
        self,
        messages,
        segmented,
        detected,
        vault: SessionVault,
        new_session: bool,
        level: Level,
        source: str,
        timings: dict[str, float],
    ):
        """Step 2: the local classifier on this turn's new content, or on the whole history for a new
        session or after a turn that could not be classified (ADR-27).

        Returns (level, source, confidence, residual spans, failure reason or None). The classifier
        judges the conversation, not the agent's own system prompt: Hermes's prompt carries host
        names, home-directory paths and product text, and with it a public question was rated
        Sensitive at 0.6 confidence, raised to Secret and kept local (portal, 2026-11-08). The system
        prompt is still detected and masked, and its rule floors still apply (ADR-18).
        """
        segs = segmented.segments
        first_new = 0 if new_session or vault.classify_all_next else new_content_start(messages)
        roles = [m["role"] for m in segmented.template]
        new_segs = [i for i, s in enumerate(segs) if s.msg >= first_new and s.text.strip() and roles[s.msg] != "system"]
        # A session that is Secret only out of doubt stays a precaution on its later turns: the
        # level is the session's floor by then, so without this its next call was routed like a
        # Secret someone chose and answered at the cloud provider from plaintext.
        in_doubt = level == Level.SECRET and vault.secret_in_doubt
        if not new_segs:
            source = "session" if source == "none" else source
            return level, source, None, [], ("low_confidence" if in_doubt else None)
        text = "\n\n".join(segs[i].text for i in new_segs)
        truncated = len(text) > _CLASSIFY_CHAR_CAP
        text = text[-_CLASSIFY_CHAR_CAP:]
        already = [segs[i].text[s.start : s.end] for i in new_segs for s in detected[i]]
        t0 = time.perf_counter()
        try:
            assessment = await self.local.assess(text, already)
        except (LocalModelUnavailable, LocalModelInvalid) as exc:
            log.warning("classifier failed, failing closed: %s", exc)
            # This turn stays local; its level is unknown, so the next turn classifies it again
            # with the rest of the conversation instead of only its own new text (ADR-27).
            vault.classify_all_next = True
            timings["classify_ms"] = (time.perf_counter() - t0) * 1000
            failure = "classifier_unavailable" if isinstance(exc, LocalModelUnavailable) else "classifier_invalid"
            return (
                max(level, self.policy.current().default_level),
                source if source != "none" else "default",
                None,
                [],
                failure,
            )
        timings["classify_ms"] = (time.perf_counter() - t0) * 1000
        vault.classify_all_next = False
        confidence = assessment.confidence
        llm_terms = [(t, ty) for t, ty in assessment.spans if not self.allowlist.allows(t) and plausible_span(t, ty)]
        proposed, note = assessment.level, ""
        if confidence < self.policy.current().confidence_threshold:
            # Low confidence: fail toward the higher level the model actually weighed (ADR-25).
            proposed, note = escalate(proposed, assessment.distribution)
        if truncated:
            proposed = max(proposed, self.policy.current().default_level)
        # A turn that is Secret only because the classifier was unsure of a lower level (or sent
        # no log-probs) is local as a precaution, not by the policy's routing of a level the
        # classifier chose. The gateway keeps such a turn off an answer model at the cloud
        # provider, where it would otherwise arrive unmasked instead of masked (ADR-41).
        if assessment.level == Level.SECRET:
            unsure = vault.secret_in_doubt = False  # the classifier chose Secret itself
        else:
            unsure = in_doubt or (proposed == Level.SECRET and proposed > level)
            vault.secret_in_doubt = vault.secret_in_doubt or unsure
        if proposed > level or source == "none":
            level, source = max(level, proposed), f"classifier{note}"
        return level, source, confidence, llm_terms, ("low_confidence" if unsure else None)

    def _sovereign_level(self, level: Level, source: str, vault: SessionVault):
        """Step 2 for a turn answered on the device (ADR-33): no classifier call, which would send
        the plaintext off this machine. The level is the deterministic floor (session, label,
        rules), at least the policy's default level, as for a turn the classifier could not judge.

        The turn was never classified, so a later turn that is not Sovereign classifies the whole
        conversation (ADR-27): otherwise a Secret request asked in Sovereign mode could reach the
        cloud model, masked, in the history of a follow-up classified on its own words.
        """
        vault.classify_all_next = True
        default = self.policy.current().default_level
        note = "sovereign" if level <= default else f"sovereign, {source}"
        return max(level, default), note, None, [], None

    def _decide(self, level: Level, segmented, task_type: str | None, force_local: str | None) -> tuple[Decision, str]:
        """Decision (ADR-5), before masking: Open and local-only turns need no tokens."""
        decision = self.policy.decide(level, task_type=task_type, has_images=segmented.has_images)
        reason = "images_not_redacted" if segmented.has_images else "policy"
        if any(LOCAL_ONLY_MARKER in s.text for s in segmented.segments):
            # The user asked for a sovereign (local-only) answer, e.g. the portal's Sovereign switch.
            # The marker is honoured wherever it appears, a document or a tool result included, so
            # it must only ever make a turn more private: the gateway answers such a turn on the
            # device, or refuses it when the local answer model sits at the cloud provider (ADR-41).
            force_local = force_local or "user_requested_local"
        if force_local:
            decision, reason = Decision.LOCAL_ONLY, force_local
        return decision, reason

    def _mask(self, segmented, detected, llm_terms, vault: SessionVault, decision: Decision, strict: bool = False):
        """Steps 3b + 5: add residual (LLM) and session-consistency spans, merge, mask.

        Masked turns mask every segment. Open turns mask only the agent's system prompt (host names,
        home paths, injected memory), which is context about the user, not content they rated Open.
        ``strict`` (the Sensitive and Secret profile, ADR-37) also masks the quasi-identifiers the
        detectors leave in clear text: weekdays, clock times, numbered site parts and districts.
        """
        segs = segmented.segments
        merged: list[list[Span]] = [[] for _ in segs]
        stats: dict[tuple[str, str], list[float]] = {}
        if decision not in (Decision.MASKED_EGRESS, Decision.GUARDED_EGRESS):
            return merged, stats
        mask_roles = {"system", "user", "assistant", "tool"} if decision == Decision.MASKED_EGRESS else {"system"}
        seg_roles = [segmented.template[s.msg]["role"] for s in segs]
        # A word the cloud model wrote itself this session (a table header, "Winner") is not
        # masked when a statistical detector proposes it again, e.g. in a tool result that
        # echoes the model's file back (ADR-23). Rules, dictionaries and vault values still are.
        authored = vault.authored
        llm_dict = {t: ty for t, ty in llm_terms if not authored(t)}
        # Text the gateway restored from the model's own output goes back as the model wrote it,
        # in its tool calls and in tool results that echo them, instead of being detected again.
        echoes = vault.echoes() if any(r in ("assistant", "tool") for r in seg_roles) else []
        regions = [
            echo_regions(seg.text, echoes) if seg_roles[i] in ("assistant", "tool") else []
            for i, seg in enumerate(segs)
        ]
        strict_masked = strict and decision == Decision.MASKED_EGRESS
        per_segment = [
            _outside(
                [sp for sp in detected[i] if sp.source not in _STATISTICAL or not authored(seg.text[sp.start : sp.end])]
                + find_terms(seg.text, llm_dict, "llm", 0.9)
                + (self.quasi.detect(seg.text) if strict_masked else []),
                regions[i],
            )
            for i, seg in enumerate(segs)
        ]
        # Every value found anywhere in this request, or already in the session vault, is masked
        # in every segment. NER is context-dependent: in the 2026-11-08 load test a name it found in
        # one message was missed in another, and the guard caught it.
        terms = {orig: ty for _, ty, orig in vault.items()}
        for i, seg in enumerate(segs):
            for sp in merge(per_segment[i]):
                terms.setdefault(seg.text[sp.start : sp.end], sp.type)
        for i, seg in enumerate(segs):
            if seg_roles[i] not in mask_roles:
                continue
            merged[i] = merge(per_segment[i] + _outside(find_terms(seg.text, terms, "session", 1.0), regions[i]))
            seg.masked = _mask_with_echoes(seg.text, merged[i], regions[i], vault)
            for sp in merged[i]:
                entry = stats.setdefault((sp.type, sp.source), [0, 0.0])
                entry[0] += 1
                entry[1] += sp.score
        return merged, stats

    def remask(self, result: SanitizeResult, extra: dict[int, list[Span]], vault: SessionVault) -> None:
        """Mask what the egress guard found, everywhere it occurs.

        ``extra`` holds guard spans with offsets into each segment's masked text. Each value is
        then masked in *every* segment, not only where the guard saw it; otherwise the vault
        match on the next pass flags the other occurrences as a leak (found in the 2026-11-08
        evaluation, where it could have counted toward the kill switch).
        """
        segs = result.segmented.segments
        values: dict[str, str] = {}
        for i, spans in extra.items():
            for s in spans:
                values[segs[i].masked[s.start : s.end]] = s.type
        for i, seg in enumerate(segs):
            tokens = [(m.start(), m.end()) for m in TOKEN_RE.finditer(seg.masked)]
            found = list(extra.get(i, [])) + find_terms(seg.masked, values, "guard", 1.0)
            # A span that overlaps an existing token is dropped rather than nesting tokens; if its
            # text really leaks, the next guard pass hits again and the turn goes local.
            keep = [s for s in merge(found) if all(s.end <= a or s.start >= b for a, b in tokens)]
            if not keep:
                continue
            seg.masked = mask_text(seg.masked, keep, vault)
            for sp in keep:
                entry = result.span_stats.setdefault((sp.type, "guard"), [0, 0.0])
                entry[0] += 1
                entry[1] += sp.score
