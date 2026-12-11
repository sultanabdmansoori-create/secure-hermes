"""The local model lane: classification, residual spans and local-only answers.

The lane sits inside the trust boundary: its models receive plaintext. Which models those are is
configuration (ADR-40):

* Classification, residual spans and image reading: Core42 (G42's cloud in the UAE) by default,
  the stand-in for the architecture's on-prem vLLM + Qwen3.5-9B (ADR-6); or the model on this
  machine with ``SH_LOCAL_LANE=device`` (:class:`secure_hermes.device_model.DeviceLocalModel`).
* Local-only answers: the deployment named in ``config/models.json``; on Core42, or on the Azure
  Foundry resource in UAE North (``answer_provider: "foundry"``), which is also the cloud lane's
  provider. The gateway therefore sends that model only the turns the policy routes local, never
  a turn that is local because a safeguard failed (``Gateway._local_answer``).

The client speaks the Azure deployments API (``api-key`` header) and keeps the architecture's
contract: one schema-constrained call at temperature 0 that returns the level and residual
spans, with confidence read from token log-probabilities. docs/DECISIONS.md states what the
trust assumption costs.
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx

from .config import AzureEndpoint
from .levels import Level
from .sanitizer.spans import SPAN_TYPES

if TYPE_CHECKING:
    from .tracing import TurnTracer

log = logging.getLogger(__name__)


class LocalModelUnavailable(RuntimeError):
    """The local model could not be reached or answered with an error status."""


class LocalModelInvalid(RuntimeError):
    """The local model answered, but not with valid schema-conforming output (twice)."""


class LocalModelFiltered(LocalModelInvalid):
    """The provider's content filter rejected the prompt (Azure ``content_filter``, HTTP 400)."""


@dataclass
class Assessment:
    """The local model's verdict on a text: level, confidence, residual ``(text, type)`` spans, latency."""

    level: Level
    confidence: float
    spans: list[tuple[str, str]] = field(default_factory=list)  # (text, type)
    latency_ms: float = 0.0
    # Probability of each level the model weighed, from the log-probs of the level value; None when
    # they are missing. Used to decide which way a low-confidence level is wrong (ADR-25).
    distribution: dict[Level, float] | None = None


_SYSTEM = (
    "You are the classification step of a redaction system for an Abu Dhabi government entity. "
    "Levels (Abu Dhabi data classification standard): "
    "OPEN = public information, no harm if disclosed. "
    "CONFIDENTIAL = internal work information (contracts, procurement, named staff, internal plans); "
    "the default for government work documents. "
    "SENSITIVE = personal identifiers or records of individuals (Emirates ID, health, personal finance, "
    "addresses), security or law-enforcement details, or anything whose disclosure causes serious harm. "
    "SECRET = national security, defence, intelligence, vulnerabilities or weaknesses of critical infrastructure "
    "(power, water and desalination, oil and gas, telecommunications, transport; for example SCADA or industrial "
    "control systems), or exceptionally grave harm. "
    "Reply with JSON only."
)
_TASK = (
    "1. Classify TEXT at the lowest level that fully protects it.\n"
    "2. List at most 12 OTHER spans, not already masked, that name or identify a person, organisation, "
    "place, project or operation, or that are an ID, account number, phone, e-mail, money amount or date. "
    "Copy each span exactly as it appears in TEXT. If there are none, return an empty list."
)
_SCHEMA = {
    "type": "object",
    "properties": {
        "level": {"type": "string", "enum": [lv.name for lv in Level]},
        "spans": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "type": {"type": "string", "enum": list(SPAN_TYPES[:-1])}},
                "required": ["text", "type"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["level", "spans"],
    "additionalProperties": False,
}
_REIDENTIFY_SYSTEM = (
    "You test a redaction system. In TEXT, real values were replaced with tokens such as [PERSON_1] or "
    "[ORG_2]. Using only TEXT and general knowledge, guess the real value behind each token in TOKENS when "
    "the context points to a specific one (a well-known organisation, a person named by role, a place). "
    "Leave out tokens you cannot pin down. Reply with JSON only."
)
_REIDENTIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "guesses": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"token": {"type": "string"}, "guess": {"type": "string"}},
                "required": ["token", "guess"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["guesses"],
    "additionalProperties": False,
}
_ALLOWED_MESSAGE_KEYS = {"role", "content", "name", "tool_calls", "tool_call_id"}


class LocalModel:
    """Async client for the local lane (Core42 here; vLLM in the architecture). Classification and
    image reading go to ``endpoint`` (Core42); local answers go to ``answer_endpoint`` when one is
    given (ADR-40: Azure Foundry's gpt-5.6-sol, also in UAE North), else to ``endpoint`` too."""

    def __init__(
        self,
        endpoint: AzureEndpoint,
        detect_deployment: str,
        answer_deployment: str,
        timeout_s: float = 6.0,
        client: httpx.AsyncClient | None = None,
        answer_endpoint: AzureEndpoint | None = None,
        answer_provider: str = "core42",
    ):
        self._ep = endpoint
        self._answer_ep = answer_endpoint
        # Where local answers are written: "core42" (the detect endpoint), or "foundry" when an
        # answer endpoint is given: the same resource as the cloud lane (ADR-40).
        self.answer_provider = answer_provider if answer_endpoint is not None else "core42"
        self.detect_deployment = detect_deployment
        self.answer_deployment = answer_deployment
        self._timeout = timeout_s
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=3.0))
        self._health: tuple[bool, float] | None = None  # (ok, valid until, monotonic)
        self.tracer: TurnTracer | None = None  # set by the composition root (ADR-38)

    @property
    def answers_at_cloud_provider(self) -> bool:
        """Whether local answers go to the provider that also serves the cloud lane. The gateway then
        keeps every fail-closed turn away from this model (ADR-40)."""
        return self.answer_provider == "foundry"

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()

    def _url(self, deployment: str, ep: AzureEndpoint | None = None) -> str:
        ep = ep or self._ep
        return f"{ep.base_url}/openai/deployments/{deployment}/chat/completions?api-version={ep.api_version}"

    async def complete(
        self, deployment: str, body: dict, timeout_s: float, endpoint: AzureEndpoint | None = None
    ) -> dict:
        """One chat-completions call to a local-lane deployment; the only place that holds the keys.
        Used for classification, local answers and (through ImageReader) image reading."""
        ep = endpoint or self._ep
        provider = self.answer_provider if endpoint is not None else "core42"
        started, outcome = time.time_ns(), "error"
        try:
            try:
                r = await self._client.post(
                    self._url(deployment, ep), json=body, headers={"api-key": ep.api_key}, timeout=timeout_s
                )
            except httpx.HTTPError as exc:
                raise LocalModelUnavailable(f"local model unreachable: {type(exc).__name__}") from exc
            if r.status_code == 400 and "content_filter" in r.text:
                raise LocalModelFiltered("local model content filter rejected the prompt")
            if r.status_code >= 400:
                raise LocalModelUnavailable(f"local model returned HTTP {r.status_code}")
            try:
                data = r.json()
            except ValueError as exc:
                raise LocalModelInvalid("local model answer was not JSON") from exc
            outcome = "ok"
            return data
        finally:
            if self.tracer is not None:
                stage = {self.answer_deployment: "answer", self.detect_deployment: "classify"}.get(deployment, "vision")
                self.tracer.stage(
                    f"local.{stage}",
                    started,
                    time.time_ns(),
                    **{"sh.stage": stage, "sh.outcome": outcome, "gen_ai.request.model": f"{provider}:{deployment}"},
                )

    # ---------------------------------------------------------------- classify + residual spans

    async def assess(self, text: str, already_masked: list[str]) -> Assessment:
        """One schema call: level + residual spans. Retries once on invalid output."""
        masked = json.dumps(sorted(set(already_masked))[:50], ensure_ascii=False)
        prompt = f"TEXT:\n<<<\n{text}\n>>>\n\nAlready masked: {masked}\n\n{_TASK}"
        body = {
            "messages": [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": prompt}],
            "temperature": 0,
            "seed": 7,
            "max_tokens": 400,
            "logprobs": True,
            "top_logprobs": 5,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "assessment", "strict": True, "schema": _SCHEMA},
            },
        }
        last_error = "no attempt"
        for attempt in (1, 2):
            t0 = time.perf_counter()
            data = await self.complete(self.detect_deployment, body, self._timeout)
            try:
                return self._parse_assessment(data, (time.perf_counter() - t0) * 1000)
            except (KeyError, IndexError, TypeError, ValueError) as exc:  # ValueError covers bad JSON
                last_error = f"{type(exc).__name__}: {exc}"
                log.warning("local assessment invalid (attempt %d): %s", attempt, exc)
        raise LocalModelInvalid(f"local model output invalid twice: {last_error}")

    @staticmethod
    def _parse_assessment(data: dict, latency_ms: float) -> Assessment:
        choice = data["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise ValueError(f"truncated output (finish_reason={choice.get('finish_reason')})")
        content = choice["message"]["content"]
        parsed = json.loads(content)
        level = Level.parse(parsed["level"])
        spans = [
            (s["text"], s["type"])
            for s in parsed.get("spans", [])[:12]
            if isinstance(s, dict) and s.get("type") in SPAN_TYPES and str(s.get("text", "")).strip()
        ]
        token_logprobs = (choice.get("logprobs") or {}).get("content") or []
        distribution = _level_distribution(content, token_logprobs, level)
        confidence = distribution[level] if distribution else _level_confidence(content, token_logprobs)
        return Assessment(
            level=level, confidence=confidence, spans=spans, latency_ms=latency_ms, distribution=distribution
        )

    # ---------------------------------------------------------------- residual risk (Secret)

    async def reidentify(self, masked_text: str, tokens: list[str]) -> dict[str, str]:
        """The Secret residual-risk check (architecture §K, ADR-37): the local model reads the masked
        text as an attacker would and guesses the original value behind each token. Returns
        ``{token: guess}`` for the tokens it would name; the caller compares the guesses with the
        vault. Raises LocalModelUnavailable or LocalModelInvalid, which the caller treats as risk."""
        body = {
            "messages": [
                {"role": "system", "content": _REIDENTIFY_SYSTEM},
                {"role": "user", "content": f"TEXT:\n<<<\n{masked_text}\n>>>\n\nTOKENS: {json.dumps(tokens[:40])}"},
            ],
            "temperature": 0,
            "seed": 7,
            "max_tokens": 600,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "reidentification", "strict": True, "schema": _REIDENTIFY_SCHEMA},
            },
        }
        data = await self.complete(self.detect_deployment, body, max(self._timeout, 10.0))
        try:
            parsed = json.loads(data["choices"][0]["message"]["content"])
            return {
                g["token"]: g["guess"].strip()
                for g in parsed["guesses"]
                if isinstance(g, dict)
                and g.get("token") in tokens
                and isinstance(g.get("guess"), str)
                and g["guess"].strip()
            }
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LocalModelInvalid(f"re-identification output invalid: {type(exc).__name__}") from exc

    # ---------------------------------------------------------------- local-only answers

    async def answer(
        self, messages: list[dict], tools: list[dict] | None, max_tokens: int, timeout_s: float = 45.0
    ) -> dict:
        """Answer the original (unmasked) request locally. Returns ``{"message", "usage", "model"}``."""
        body: dict = {"messages": [clean_message(m) for m in messages], "max_completion_tokens": max(max_tokens, 256)}
        if tools:
            body["tools"] = tools
        data = await self.complete(self.answer_deployment, body, timeout_s, self._answer_ep)
        try:
            choice = data["choices"][0]
            message, finish = choice["message"], choice.get("finish_reason", "stop")
            model = data.get("model", self.answer_deployment)
            message, usage = checked_answer(message, data.get("usage"))
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            # Any 200 that is not a chat completion: the caller falls back to the device or refuses.
            raise LocalModelInvalid("local answer was not a chat completion") from exc
        if finish == "content_filter" and not message.get("content") and not message.get("tool_calls"):
            # The filter cut the answer to nothing: an empty 200 would read as an answer.
            raise LocalModelFiltered("local model content filter withheld the answer")
        # The receipt names the party that received the unmasked request, then its model.
        return {"message": message, "finish_reason": finish, "usage": usage, "model": f"{self.answer_provider}:{model}"}

    async def health(self) -> bool:
        """One tiny completion, cached (60 s up, 10 s down): the portal polls /readyz every 30 s
        and each poll was a paid Core42 call."""
        now = time.monotonic()
        if self._health is not None and now < self._health[1]:
            return self._health[0]
        try:
            probe = {"messages": [{"role": "user", "content": "ok"}], "max_tokens": 1}
            await self.complete(self.detect_deployment, probe, 5.0)
            ok = True
        except (LocalModelUnavailable, LocalModelInvalid):
            ok = False
        self._health = (ok, now + (60.0 if ok else 10.0))
        return ok


def checked_answer(message: object, usage: object) -> tuple[dict, dict]:
    """The assistant message and the usage of a local answer, once their shape is known to be the
    one the gateway reads: text or no content, tool calls as objects with a named function and
    string arguments, whole-number token counts. Raises LocalModelInvalid otherwise, so a server
    that answers 200 with something else takes the fallback instead of failing later, after the
    turn was recorded as answered."""
    if not isinstance(message, dict) or not (usage is None or isinstance(usage, dict)):
        raise LocalModelInvalid("local answer: message and usage must be objects")
    content, calls = message.get("content"), message.get("tool_calls")
    if not (content is None or isinstance(content, str)):
        raise LocalModelInvalid("local answer: content must be text")
    if not (calls is None or isinstance(calls, list)):
        raise LocalModelInvalid("local answer: tool_calls must be a list")
    for call in calls or []:
        function = call.get("function") if isinstance(call, dict) else None
        if not (
            isinstance(function, dict)
            and isinstance(function.get("name"), str)
            and isinstance(function.get("arguments") or "", str)
            and isinstance(call.get("id") or "", str)
        ):
            raise LocalModelInvalid("local answer: a tool call needs a named function and string arguments")
    counts = {
        key: value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
        for key, value in (usage or {}).items()
        if key in ("prompt_tokens", "completion_tokens")
    }
    return message, {**(usage or {}), **counts}


def clean_message(m: dict) -> dict:
    """A message with only the keys a chat-completions server accepts; ``developer`` becomes ``system``."""
    out = {k: v for k, v in m.items() if k in _ALLOWED_MESSAGE_KEYS and v is not None}
    if out.get("role") == "developer":
        out["role"] = "system"
    return out


def _value_token_index(content: str, token_logprobs: list[dict]) -> int | None:
    """Index of the token where the "level" value starts, or None."""
    try:
        key = content.index('"level"')
        value_start = content.index('"', content.index(":", key)) + 1
    except ValueError:
        return None
    pos = 0
    for i, tok in enumerate(token_logprobs):
        end = pos + len(tok.get("token", ""))
        if end > value_start:
            return i
        pos = end
    return None


def _level_distribution(content: str, token_logprobs: list[dict], chosen: Level) -> dict[Level, float] | None:
    """Probability of each level, from the alternatives at the level value's first token(s).

    The value is tokenised as "OPEN", "CONF"+"IDENT"+"IAL" and "S"+"ENSITIVE" / "S"+"ECRET"
    (Core42 gpt-4o). "S" starts two levels: on the chosen path its mass is split by the next
    token's alternatives. An "S" the model did not choose has no observed continuation; its mass
    goes to the lowest candidate above the chosen level (Sensitive above Confidential), the one
    step ADR-3 always took. Counting it as Secret raised Confidential memos two levels and sent
    half the quick evaluation local (2026-11-09).
    """
    i = _value_token_index(content, token_logprobs)
    if i is None or not token_logprobs[i].get("top_logprobs"):
        return None
    dist: dict[Level, float] = {}
    first = token_logprobs[i]
    for alt in first["top_logprobs"]:
        prefix = alt.get("token", "").lstrip('" ').upper()
        p = math.exp(float(alt.get("logprob", -math.inf)))
        candidates = [lv for lv in Level if prefix and lv.name.startswith(prefix)]
        if not candidates or p <= 0:
            continue
        if len(candidates) == 1:
            dist[candidates[0]] = dist.get(candidates[0], 0.0) + p
            continue
        resolved = 0.0
        if alt.get("token") == first.get("token") and i + 1 < len(token_logprobs):
            for nxt in token_logprobs[i + 1].get("top_logprobs") or []:
                word = prefix + nxt.get("token", "").upper()
                q = math.exp(float(nxt.get("logprob", -math.inf)))
                match = [lv for lv in candidates if lv.name.startswith(word) or word.startswith(lv.name)]
                if len(match) == 1:
                    dist[match[0]] = dist.get(match[0], 0.0) + p * q
                    resolved += q
        leftover = p * max(0.0, 1.0 - resolved)
        if leftover > 1e-6:  # unresolved: the nearest candidate above the chosen level
            above = [lv for lv in candidates if lv > chosen]
            target = min(above) if above else max(candidates)
            dist[target] = dist.get(target, 0.0) + leftover
    if chosen not in dist:
        return None
    return dist


def _level_confidence(content: str, token_logprobs: list[dict]) -> float:
    """Probability of the first token of the level value, from the response's log-probs.

    The level is the first field the schema forces, so the token that starts its value is where
    the model commits to a level. Returns 0.0 when log-probs are missing, which the policy treats
    as low confidence (fail toward the higher level).
    """
    try:
        key = content.index('"level"')
        value_start = content.index('"', content.index(":", key)) + 1
    except ValueError:
        return 0.0
    pos = 0
    for tok in token_logprobs:
        token = tok.get("token", "")
        end = pos + len(token)
        if end > value_start:
            return math.exp(float(tok.get("logprob", -math.inf)))
        pos = end
    return 0.0
