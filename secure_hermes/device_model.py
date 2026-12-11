"""The on-device model: Qwen3.5-9B on this machine, the architecture's local model (ADR-4, ADR-33, ADR-36).

The architecture's local lane is Qwen3.5-9B on hardware the organisation owns. This build first
used Core42, a cloud in the UAE, as a stand-in (ADR-6), so every Confidential+ turn left the machine
to be classified, and Secret turns left it again to be answered. With ``SH_DEVICE_MODEL_URL`` set,
a model served on this machine takes those roles: llama.cpp's ``llama-server`` with Qwen3.5-9B
(``scripts/device_model.sh``), or any server that speaks OpenAI Chat Completions (vLLM, Ollama).

* :class:`DeviceModel` answers turns on the device: Sovereign turns (ADR-33) and, when it is the
  local lane, every local-only turn.
* :class:`DeviceLocalModel` is the local lane on the device (``SH_LOCAL_LANE``, ADR-36): the same
  schema-constrained classification call as Core42's (level, residual spans, confidence from token
  log-probabilities), and local-only answers. Image reading stays on Core42 unless the device model
  has a vision projector (``SH_DEVICE_VISION=1``).

Neither falls back to another model: an error is a typed error, which the gateway turns into
``503 SH_LOCAL_ONLY_UNAVAILABLE`` or, for the classifier, a fail-closed local turn. Qwen's thinking
is switched off per request (and by the server script); any ``<think>`` block that still arrives is
dropped, so the user sees the answer only.

Priority (architecture §G: "text masking first"): llama-server serves ``SH_DEVICE_PARALLEL`` requests
at once and has no priorities of its own, so answers may hold at most all but one of its slots. A
long local answer then never makes the next user's classification wait behind it.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import TYPE_CHECKING

import httpx

from .local_model import LocalModel, LocalModelInvalid, LocalModelUnavailable, checked_answer, clean_message

if TYPE_CHECKING:
    from .config import AzureEndpoint
    from .metrics import Metrics
    from .tracing import TurnTracer

_THINK_BLOCK = re.compile(r"<think>.*?(?:</think>|\Z)\s*", re.DOTALL)
_NO_THINKING = {"enable_thinking": False}  # Qwen3.5: answer without thinking


def strip_thinking(content: str) -> str:
    """The answer without Qwen's thinking: ``<think>…</think>`` blocks, a block cut off at the
    output limit, and the thinking before a lone ``</think>`` (a template that opened the block in
    the prompt)."""
    if "</think>" in content and "<think>" not in content:
        content = content.rsplit("</think>", 1)[1]
    return _THINK_BLOCK.sub("", content).strip()


class DeviceModel:
    """Async client for a model served on this machine (OpenAI Chat Completions, no key)."""

    def __init__(
        self,
        base_url: str,
        model_name: str,
        timeout_s: float = 120.0,
        client: httpx.AsyncClient | None = None,
        parallel: int = 2,
    ):
        self.base_url = base_url.rstrip("/")
        self.model_name = model_name
        self._timeout = timeout_s
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=2.0))
        self._health: tuple[bool, float] | None = None  # (ok, valid until, monotonic)
        # Answers may use all slots but one, so a classification never queues behind answers.
        self.answer_slots = max(1, parallel - 1)
        self._answers = asyncio.Semaphore(self.answer_slots)
        self.metrics: Metrics | None = None  # set by the composition root; content-free counters
        self.tracer: TurnTracer | None = None  # set by the composition root (ADR-38)
        self._closed = False

    async def aclose(self) -> None:
        """Close the HTTP client (once; the local lane and the Sovereign lane share it)."""
        if not self._closed:
            self._closed = True
            await self._client.aclose()

    async def complete(self, body: dict, timeout_s: float | None = None, *, stage: str = "answer") -> dict:
        """One chat-completions call on the device. ``body`` gets the model name and thinking off;
        returns the server's JSON. Records the stage's time and the prefix-cache use when metrics
        are attached."""
        payload = {"model": self.model_name, "chat_template_kwargs": _NO_THINKING, "stream": False, **body}
        t0 = time.perf_counter()
        try:
            r = await self._client.post(
                f"{self.base_url}/chat/completions", json=payload, timeout=timeout_s or self._timeout
            )
        except httpx.HTTPError as exc:
            self._health = (False, time.monotonic() + 5.0)
            self._record(stage, "error", time.perf_counter() - t0)
            raise LocalModelUnavailable(f"device model unreachable: {type(exc).__name__}") from exc
        if r.status_code >= 400:
            self._record(stage, "error", time.perf_counter() - t0)
            if r.status_code == 400:  # e.g. the prompt does not fit the server's context
                raise LocalModelInvalid("device model refused the request (HTTP 400)")
            raise LocalModelUnavailable(f"device model returned HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError as exc:
            self._record(stage, "error", time.perf_counter() - t0)
            raise LocalModelInvalid("device model answer was not JSON") from exc
        self._record(stage, "ok", time.perf_counter() - t0, data.get("timings") if isinstance(data, dict) else None)
        return data

    async def vision_complete(self, deployment: str, body: dict, timeout_s: float) -> dict:
        """The image-reading call (``ImageReader``'s transport) on the device; ``deployment`` is unused."""
        return await self.complete(body, timeout_s, stage="vision")

    def _record(self, stage: str, outcome: str, seconds: float, timings: dict | None = None) -> None:
        """Content-free metrics for one call: its time, its outcome, and how many prompt tokens came
        from llama-server's prefix cache (``timings.cache_n``) versus were computed (``prompt_n``).
        With a tracer, the call is also a span under the current model call (ADR-38)."""
        if self.tracer is not None:
            end = time.time_ns()
            hit = timings.get("cache_n") if isinstance(timings, dict) else None
            self.tracer.stage(
                f"local.{stage}",
                end - int(seconds * 1e9),
                end,
                **{
                    "sh.stage": stage,
                    "sh.outcome": outcome,
                    "gen_ai.request.model": f"device:{self.model_name}",
                    **({"gen_ai.usage.cache_read_tokens": hit} if isinstance(hit, int) else {}),
                },
            )
        if self.metrics is None:
            return
        self.metrics.inc("sh_local_calls_total", stage=stage, outcome=outcome)
        self.metrics.observe("sh_local_stage_seconds", seconds, stage=stage)
        if isinstance(timings, dict):
            hit, miss = timings.get("cache_n"), timings.get("prompt_n")
            if isinstance(hit, int) and isinstance(miss, int):
                self.metrics.inc("sh_local_prompt_tokens_total", max(0, hit), cache="hit")
                self.metrics.inc("sh_local_prompt_tokens_total", max(0, miss), cache="miss")

    async def answer(
        self, messages: list[dict], tools: list[dict] | None, max_tokens: int, timeout_s: float | None = None
    ) -> dict:
        """Answer the original (unmasked) request on this machine. Returns ``{"message",
        "finish_reason", "usage", "model"}`` like ``LocalModel.answer``; tool calls pass through."""
        body: dict = {"messages": [clean_message(m) for m in messages], "max_tokens": max_tokens}
        if tools:
            body["tools"] = tools
        async with self._answers:
            data = await self.complete(body, timeout_s, stage="answer")
        try:
            choice = data["choices"][0]
            message, usage = checked_answer(choice["message"], data.get("usage"))
            content = strip_thinking(message.get("content") or "")
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LocalModelInvalid("device model answer had no message") from exc
        out: dict = {"role": "assistant", "content": content}
        if message.get("tool_calls"):
            out["tool_calls"] = message["tool_calls"]
        return {
            "message": out,
            "finish_reason": choice.get("finish_reason") or "stop",
            "usage": usage,
            "model": self.model_name,
        }

    async def health(self) -> bool:
        """Whether the server lists its models (llama-server answers 503 while loading). Cached for
        10 s when up and 5 s when down: the portal polls /readyz every 30 s."""
        now = time.monotonic()
        if self._health is not None and now < self._health[1]:
            return self._health[0]
        try:
            ok = (await self._client.get(f"{self.base_url}/models", timeout=3.0)).status_code == 200
        except httpx.HTTPError:
            ok = False
        self._health = (ok, now + (10.0 if ok else 5.0))
        return ok


class DeviceLocalModel(LocalModel):
    """The local lane on this machine (ADR-36): classification, residual spans and local-only
    answers by the on-device model, through the same contract as :class:`LocalModel`.

    ``assess`` is inherited unchanged: one schema-constrained call at temperature 0 whose level
    confidence comes from the log-probabilities of the level value (llama-server returns them in
    the OpenAI format). Only the transport differs: no key, no deployments, the device's model name.
    """

    answer_provider = "device"

    def __init__(self, device: DeviceModel, assess_timeout_s: float = 20.0):
        self.device = device
        self.detect_deployment = self.answer_deployment = device.model_name
        self._timeout = assess_timeout_s
        self._health = None

    async def aclose(self) -> None:
        """Close the device client (idempotent)."""
        await self.device.aclose()

    async def complete(
        self, deployment: str, body: dict, timeout_s: float, endpoint: AzureEndpoint | None = None
    ) -> dict:
        """The classification call on the device (``deployment`` is the device model's name; no endpoint)."""
        return await self.device.complete(body, timeout_s, stage="classify")

    async def answer(
        self, messages: list[dict], tools: list[dict] | None, max_tokens: int, timeout_s: float | None = None
    ) -> dict:
        """Answer a local-only turn on the device; the model id says so (``device:<name>``)."""
        res = await self.device.answer(messages, tools, max(max_tokens, 256), timeout_s)
        return {**res, "model": f"device:{res.get('model')}"}

    async def health(self) -> bool:
        """The device server's health."""
        return await self.device.health()

    async def warm(self) -> None:
        """One classification at start-up, so the first user's call does not pay the model's cold
        start (13 s measured) and the system prompt sits in the prefix cache."""
        try:
            await self.assess("Warm-up: what are the public opening hours of the library?", [])
        except (LocalModelUnavailable, LocalModelInvalid):
            pass  # readiness reports the device's state; the first real call fails closed if needed
