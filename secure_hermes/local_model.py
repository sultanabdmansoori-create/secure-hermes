"""The local model lane: classification, residual spans and local-only answers.

ADR-6: in this deliverable the "local" model is Core42 (G42 sovereign cloud, in the UAE),
standing in for the on-prem vLLM + Qwen3.5-9B of the architecture. It receives plaintext, so it
sits *inside* the trust boundary by assumption; docs/DECISIONS.md states what that assumption
costs. The client speaks the Azure deployments API (``api-key`` header), which is what Core42
exposes, and keeps the architecture's contract: one schema-constrained call at temperature 0
that returns the level and residual spans, with confidence read from token log-probabilities.
"""
from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass, field

import httpx

from .config import AzureEndpoint
from .levels import Level
from .sanitizer.spans import SPAN_TYPES

log = logging.getLogger(__name__)


class LocalModelUnavailable(RuntimeError):
    """The local model could not be reached or answered with an error status."""


class LocalModelInvalid(RuntimeError):
    """The local model answered, but not with valid schema-conforming output (twice)."""


@dataclass
class Assessment:
    level: Level
    confidence: float
    spans: list[tuple[str, str]] = field(default_factory=list)  # (text, type)
    latency_ms: float = 0.0


_SYSTEM = (
    "You are the classification step of a redaction system for an Abu Dhabi government entity. "
    "Levels (Abu Dhabi data classification standard): "
    "OPEN = public information, no harm if disclosed. "
    "CONFIDENTIAL = internal work information (contracts, procurement, named staff, internal plans); "
    "the default for government work documents. "
    "SENSITIVE = personal identifiers or records of individuals (Emirates ID, health, personal finance, "
    "addresses), security or law-enforcement details, or anything whose disclosure causes serious harm. "
    "SECRET = national security, defence, critical-infrastructure vulnerabilities, or exceptionally grave harm. "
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
_ALLOWED_MESSAGE_KEYS = {"role", "content", "name", "tool_calls", "tool_call_id"}


class LocalModel:
    """Async client for the local lane (Core42 here; vLLM in the architecture)."""

    def __init__(self, endpoint: AzureEndpoint, detect_deployment: str, answer_deployment: str,
                 timeout_s: float = 6.0, client: httpx.AsyncClient | None = None):
        self._ep = endpoint
        self.detect_deployment = detect_deployment
        self.answer_deployment = answer_deployment
        self._timeout = timeout_s
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=3.0))
        self._health: tuple[bool, float] | None = None  # (ok, valid until, monotonic)

    async def aclose(self) -> None:
        await self._client.aclose()

    def _url(self, deployment: str) -> str:
        return f"{self._ep.base_url}/openai/deployments/{deployment}/chat/completions?api-version={self._ep.api_version}"

    async def _post(self, deployment: str, body: dict, timeout_s: float) -> dict:
        try:
            r = await self._client.post(self._url(deployment), json=body, headers={"api-key": self._ep.api_key},
                                        timeout=timeout_s)
        except httpx.HTTPError as exc:
            raise LocalModelUnavailable(f"local model unreachable: {type(exc).__name__}") from exc
        if r.status_code == 400 and "content_filter" in r.text:
            raise LocalModelInvalid("local model content filter rejected the prompt")
        if r.status_code >= 400:
            raise LocalModelUnavailable(f"local model returned HTTP {r.status_code}")
        return r.json()

    # ---------------------------------------------------------------- classify + residual spans

    async def assess(self, text: str, already_masked: list[str]) -> Assessment:
        """One schema call: level + residual spans. Retries once on invalid output."""
        prompt = (f"TEXT:\n<<<\n{text}\n>>>\n\nAlready masked: {json.dumps(sorted(set(already_masked))[:50], ensure_ascii=False)}"
                  f"\n\n{_TASK}")
        body = {
            "messages": [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": prompt}],
            "temperature": 0,
            "seed": 7,
            "max_tokens": 400,
            "logprobs": True,
            "top_logprobs": 2,
            "response_format": {"type": "json_schema", "json_schema": {"name": "assessment", "strict": True, "schema": _SCHEMA}},
        }
        last_error = "no attempt"
        for attempt in (1, 2):
            t0 = time.perf_counter()
            data = await self._post(self.detect_deployment, body, self._timeout)
            try:
                return self._parse_assessment(data, (time.perf_counter() - t0) * 1000)
            except (KeyError, ValueError, json.JSONDecodeError) as exc:
                last_error = str(exc)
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
        spans = [(s["text"], s["type"]) for s in parsed.get("spans", [])[:12]
                 if isinstance(s, dict) and s.get("type") in SPAN_TYPES and str(s.get("text", "")).strip()]
        confidence = _level_confidence(content, (choice.get("logprobs") or {}).get("content") or [])
        return Assessment(level=level, confidence=confidence, spans=spans, latency_ms=latency_ms)

    # ---------------------------------------------------------------- local-only answers

    async def answer(self, messages: list[dict], tools: list[dict] | None, max_tokens: int,
                     timeout_s: float = 45.0) -> dict:
        """Answer the original (unmasked) request locally. Returns ``{"message", "usage", "model"}``."""
        body: dict = {"messages": [_clean_message(m) for m in messages], "max_completion_tokens": max(max_tokens, 256)}
        if tools:
            body["tools"] = tools
        data = await self._post(self.answer_deployment, body, timeout_s)
        try:
            choice = data["choices"][0]
            return {"message": choice["message"], "finish_reason": choice.get("finish_reason", "stop"),
                    "usage": data.get("usage", {}), "model": data.get("model", self.answer_deployment)}
        except (KeyError, IndexError) as exc:
            raise LocalModelInvalid("local answer had no choices") from exc

    async def health(self) -> bool:
        """One tiny completion, cached (60 s up, 10 s down): the portal polls /readyz every 30 s
        and each poll was a paid Core42 call."""
        now = time.monotonic()
        if self._health is not None and now < self._health[1]:
            return self._health[0]
        try:
            await self._post(self.detect_deployment, {"messages": [{"role": "user", "content": "ok"}], "max_tokens": 1}, 5.0)
            ok = True
        except (LocalModelUnavailable, LocalModelInvalid):
            ok = False
        self._health = (ok, now + (60.0 if ok else 10.0))
        return ok


def _clean_message(m: dict) -> dict:
    out = {k: v for k, v in m.items() if k in _ALLOWED_MESSAGE_KEYS and v is not None}
    if out.get("role") == "developer":
        out["role"] = "system"
    return out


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
