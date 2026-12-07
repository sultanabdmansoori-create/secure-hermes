"""The on-device model: the strict Sovereign lane (ADR-33).

The architecture's local lane is Qwen3.5-9B on hardware the organisation owns; this build's local
lane is Core42, a cloud in the UAE (ADR-6), so a Sovereign turn still left the machine twice (to be
classified and to be answered). With ``SH_DEVICE_MODEL_URL`` set, Sovereign turns are answered by
a model served on this machine instead: llama.cpp's ``llama-server`` with Qwen3.5-9B
(``scripts/device_model.sh``), or any server that speaks OpenAI Chat Completions (vLLM, Ollama).

The client mirrors ``LocalModel.answer``: same arguments, same result shape, the same typed
errors, which the gateway turns into ``503 SH_LOCAL_ONLY_UNAVAILABLE``. It never falls back to
another model. Qwen's thinking is switched off per request (and by the server script); any
``<think>`` block that still arrives is dropped, so the user sees the answer only.
"""

from __future__ import annotations

import re
import time

import httpx

from .local_model import LocalModelInvalid, LocalModelUnavailable, clean_message

_THINK_BLOCK = re.compile(r"<think>.*?(?:</think>|\Z)\s*", re.DOTALL)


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
        self, base_url: str, model_name: str, timeout_s: float = 120.0, client: httpx.AsyncClient | None = None
    ):
        self.base_url = base_url.rstrip("/")
        self.model_name = model_name
        self._timeout = timeout_s
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=2.0))
        self._health: tuple[bool, float] | None = None  # (ok, valid until, monotonic)

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()

    async def answer(
        self, messages: list[dict], tools: list[dict] | None, max_tokens: int, timeout_s: float | None = None
    ) -> dict:
        """Answer the original (unmasked) request on this machine. Returns ``{"message",
        "finish_reason", "usage", "model"}`` like ``LocalModel.answer``; tool calls pass through."""
        body: dict = {
            "model": self.model_name,
            "messages": [clean_message(m) for m in messages],
            "max_tokens": max_tokens,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},  # Qwen3.5: answer without thinking
        }
        if tools:
            body["tools"] = tools
        try:
            r = await self._client.post(
                f"{self.base_url}/chat/completions", json=body, timeout=timeout_s or self._timeout
            )
        except httpx.HTTPError as exc:
            self._health = (False, time.monotonic() + 5.0)
            raise LocalModelUnavailable(f"device model unreachable: {type(exc).__name__}") from exc
        if r.status_code == 400:  # e.g. the prompt does not fit the server's context
            raise LocalModelInvalid("device model refused the request (HTTP 400)")
        if r.status_code >= 400:
            raise LocalModelUnavailable(f"device model returned HTTP {r.status_code}")
        try:
            data = r.json()
            choice = data["choices"][0]
            message = choice["message"]
            content = strip_thinking(message.get("content") or "")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LocalModelInvalid("device model answer had no message") from exc
        out: dict = {"role": "assistant", "content": content}
        if message.get("tool_calls"):
            out["tool_calls"] = message["tool_calls"]
        return {
            "message": out,
            "finish_reason": choice.get("finish_reason") or "stop",
            "usage": data.get("usage") or {},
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
