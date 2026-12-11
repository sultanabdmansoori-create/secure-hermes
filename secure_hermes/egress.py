"""Cloud egress (architecture §D step 7, interface I7).

ADR-7: the cloud lane is Azure AI Foundry, standing in for the direct Anthropic/OpenAI APIs. The
primary route is GPT-6.1 Sol over the Responses API (Foundry rejects function tools for GPT-6.x
on Chat Completions); the secondary is GPT-5.6 Sol over Chat Completions. Both are normalised
to the same small event stream, so the gateway does not care which one answered.

Retry policy (§K): two retries with jittered backoff on 429/5xx/timeouts *before the first
token*, then the next route. Nothing is retried after the first token.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass

import httpx

from .config import AzureEndpoint, CloudModel

log = logging.getLogger(__name__)

# The 40-token surrogate contract (§C). Byte-stable so the provider's prompt cache can hit.
SURROGATE_CONTRACT = (
    "Values written as [TYPE_n] stand for real values withheld locally. Copy them exactly, never "
    "invent new ones, and write calculations on them as <calc: [AMOUNT_1] * 0.1>."
)


@dataclass
class TextDelta:
    """A chunk of the cloud model's answer text (masked; restored locally before display)."""

    text: str


@dataclass
class ReasoningDelta:
    """The cloud model's reasoning summary (over masked text; restored locally before display)."""

    text: str


@dataclass
class ToolCall:
    """A complete tool call from the cloud model; ``arguments`` is its JSON string, still masked."""

    id: str
    name: str
    arguments: str


@dataclass
class Finished:
    """End of a completion: why it stopped and the provider's token usage."""

    finish_reason: str
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0  # input tokens the provider served from its prompt cache (§G)


@dataclass
class RouteSelected:
    """The route that produced the first token, and the attempt on that route that did."""

    model: CloudModel
    attempts: int


Event = TextDelta | ReasoningDelta | ToolCall | Finished | RouteSelected


class ProviderError(RuntimeError):
    """A provider call or stream failed.

    ``retryable`` marks failures worth another attempt on the same route (408, 429, 5xx, network and
    stream errors, no first token in time); ``code`` is a short cause such as ``http_429`` or ``timeout``.
    """

    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False, code: str | None = None):
        super().__init__(message)
        self.status, self.retryable, self.code = status, retryable, code


class EgressFailed(RuntimeError):
    """Every route failed before its first token."""

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code


class CloudEgress:
    """Client for the cloud routes: one normalised event stream, whichever route or API answers.

    Routes are tried in order, with retries and fallback only before the first token, and the
    surrogate contract is prepended to every request.
    """

    def __init__(
        self,
        endpoint: AzureEndpoint,
        models: tuple[CloudModel, ...],
        *,
        connect_s: float = 5.0,
        first_token_s: float = 20.0,
        total_s: float = 45.0,
        client: httpx.AsyncClient | None = None,
        backoff_s: tuple[float, ...] = (0.5, 2.0),
    ):
        self._ep = endpoint
        self.models = models
        self._first_token_s = first_token_s
        self._total_s = total_s
        self._backoff = backoff_s
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(total_s, connect=connect_s))

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()

    async def stream(
        self, messages: list[dict], tools: list[dict] | None, max_tokens: int, tool_choice: str | None = None
    ) -> AsyncIterator[Event]:
        """Stream one completion, with retries and route fallback before the first token.

        ``tool_choice="none"`` keeps the tools in the request (the history refers to them) but
        forbids new calls: the gateway uses it for the last call of a turn at the tool limit.
        """
        messages = _with_contract(messages)
        last: ProviderError | None = None
        for model in self.models:
            for attempt in range(len(self._backoff) + 1):
                gen = self._stream_once(model, messages, tools, max_tokens, tool_choice)
                deadline = time.monotonic() + self._total_s
                try:
                    first = await asyncio.wait_for(gen.__anext__(), self._first_token_s)
                except (TimeoutError, ProviderError, StopAsyncIteration) as exc:
                    await gen.aclose()
                    err = exc if isinstance(exc, ProviderError) else self._no_first_event(model, exc)
                    last = err
                    log.warning("egress %s attempt %d failed: %s", model.name, attempt + 1, err)
                    if not err.retryable:
                        break  # e.g. a 400: retrying the same route cannot help
                    if attempt < len(self._backoff):
                        await asyncio.sleep(self._backoff[attempt] * (0.5 + random.random()))
                    continue
                yield RouteSelected(model, attempt + 1)
                yield first
                try:
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise ProviderError("total egress budget exceeded", code="timeout")
                        yield await asyncio.wait_for(gen.__anext__(), remaining)
                except StopAsyncIteration:
                    return
                except TimeoutError as exc:
                    raise ProviderError("total egress budget exceeded", code="timeout") from exc
                finally:
                    await gen.aclose()
        code = last.code if last else None
        raise EgressFailed(f"all cloud routes failed: {last}", code=code)

    def _no_first_event(self, model: CloudModel, exc: BaseException) -> ProviderError:
        """The retryable error for a call that produced no event: too slow, or an empty stream."""
        if isinstance(exc, StopAsyncIteration):
            return ProviderError(f"{model.name}: empty stream", retryable=True, code="stream_error")
        return ProviderError(
            f"{model.name}: no first token in {self._first_token_s:.0f}s", retryable=True, code="timeout"
        )

    # ---------------------------------------------------------------- transports

    async def _stream_once(
        self, model: CloudModel, messages, tools, max_tokens, tool_choice=None
    ) -> AsyncGenerator[Event, None]:
        if model.transport == "responses":
            async for ev in self._responses(model, messages, tools, max_tokens, tool_choice):
                yield ev
        else:
            async for ev in self._chat(model, messages, tools, max_tokens, tool_choice):
                yield ev

    async def _open(self, url: str, body: dict):
        req = self._client.build_request("POST", url, json=body, headers={"api-key": self._ep.api_key})
        try:
            resp = await self._client.send(req, stream=True)
        except httpx.HTTPError as exc:
            raise ProviderError(f"provider unreachable: {type(exc).__name__}", retryable=True, code="network") from exc
        if resp.status_code >= 400:
            text = (await resp.aread()).decode("utf-8", "replace")
            await resp.aclose()
            retryable = resp.status_code in (408, 429) or resp.status_code >= 500
            code = "content_filter" if "content_filter" in text else f"http_{resp.status_code}"
            raise ProviderError(
                f"provider HTTP {resp.status_code}", status=resp.status_code, retryable=retryable, code=code
            )
        return resp

    async def _responses(
        self, model: CloudModel, messages, tools, max_tokens, tool_choice=None
    ) -> AsyncIterator[Event]:
        """Stream one call over the Responses API as provider-neutral events."""
        body = _responses_body(model, messages, tools, max_tokens, tool_choice)
        resp = await self._open(f"{self._ep.base_url}/openai/v1/responses", body)
        saw_tool = streamed_reasoning = False
        try:
            async for data in _sse_data(resp):
                kind = data.get("type", "")
                if kind in ("response.output_text.delta", "response.refusal.delta"):
                    if data.get("delta"):
                        yield TextDelta(data["delta"])
                elif kind == "response.reasoning_summary_text.delta" and data.get("delta"):
                    streamed_reasoning = True
                    yield ReasoningDelta(data["delta"])
                elif kind == "response.output_item.done":
                    ev = _finished_item(data.get("item") or {}, streamed_reasoning)
                    if ev is not None:
                        saw_tool = saw_tool or isinstance(ev, ToolCall)
                        yield ev
                elif kind in ("response.completed", "response.incomplete"):
                    yield _responses_finished(kind, data, saw_tool)
                    return
                elif kind in ("response.failed", "error"):
                    err = data.get("response", {}).get("error") or data.get("error") or data
                    raise ProviderError(f"provider stream error: {str(err)[:200]}", retryable=True, code="stream_error")
        finally:
            await resp.aclose()
        # The stream closed with no response.completed: a cut-off answer is a failure, never a
        # short answer reported as complete.
        raise _truncated()

    async def _chat(self, model: CloudModel, messages, tools, max_tokens, tool_choice=None) -> AsyncIterator[Event]:
        body: dict = {
            "messages": messages,
            "max_completion_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if model.reasoning_effort:
            body["reasoning_effort"] = model.reasoning_effort
        if tools:
            body["tools"] = tools
            if tool_choice:
                body["tool_choice"] = tool_choice
        url = (
            f"{self._ep.base_url}/openai/deployments/{model.deployment}/chat/completions"
            f"?api-version={self._ep.api_version}"
        )
        resp = await self._open(url, body)
        calls: dict[int, dict] = {}
        finish = ""
        usage: dict = {}
        try:
            async for data in _sse_data(resp):
                if data.get("usage"):
                    usage = data["usage"]
                for choice in data.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        yield TextDelta(delta["content"])
                    if delta.get("reasoning_content"):  # providers that stream reasoning on Chat Completions
                        yield ReasoningDelta(delta["reasoning_content"])
                    for tc in delta.get("tool_calls") or []:
                        slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                        slot["id"] = tc.get("id") or slot["id"]
                        fn = tc.get("function") or {}
                        slot["name"] += fn.get("name") or ""
                        slot["arguments"] += fn.get("arguments") or ""
                    if choice.get("finish_reason"):
                        finish = choice["finish_reason"]
        finally:
            await resp.aclose()
        if not finish:  # the stream closed before any finish_reason: cut off, not complete
            raise _truncated()
        for _, c in sorted(calls.items()):
            yield ToolCall(c["id"], c["name"], c["arguments"] or "{}")
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        yield Finished(finish, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)), int(cached))


# ---------------------------------------------------------------- format conversion


def _with_contract(messages: list[dict]) -> list[dict]:
    """Prepend the surrogate contract as the first system message (byte-stable prefix)."""
    return [{"role": "system", "content": SURROGATE_CONTRACT}, *messages]


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def to_responses_input(messages: list[dict]) -> tuple[str, list[dict]]:
    """Chat Completions messages -> (instructions, Responses input items)."""
    instructions: list[str] = []
    items: list[dict] = []
    for m in messages:
        role = m["role"]
        if role == "system":
            instructions.append(_text_of(m.get("content")))
        elif role == "user":
            items.append({"role": "user", "content": _text_of(m.get("content"))})
        elif role == "assistant":
            text = _text_of(m.get("content"))
            if text:
                items.append({"role": "assistant", "content": text})
            for call in m.get("tool_calls") or []:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call["id"],
                        "name": call["function"]["name"],
                        "arguments": call["function"]["arguments"],
                    }
                )
        elif role == "tool":
            items.append(
                {"type": "function_call_output", "call_id": m["tool_call_id"], "output": _text_of(m.get("content"))}
            )
    return "\n\n".join(i for i in instructions if i), items


def _responses_body(model: CloudModel, messages, tools, max_tokens: int, tool_choice) -> dict:
    """The Responses API request for one call (stateless: store=False)."""
    instructions, items = to_responses_input(messages)
    body: dict = {
        "model": model.deployment,
        "input": items,
        "max_output_tokens": max_tokens,
        "stream": True,
        "store": False,
    }
    if instructions:
        body["instructions"] = instructions
    if model.reasoning_effort:
        body["reasoning"] = {"effort": model.reasoning_effort}
        if model.reasoning_summary:  # the model's thinking, shown to the user (ADR-21)
            body["reasoning"]["summary"] = model.reasoning_summary
    if tools:
        body["tools"] = [_responses_tool(t) for t in tools]
        if tool_choice:
            body["tool_choice"] = tool_choice
    return body


def _finished_item(item: dict, streamed_reasoning: bool) -> Event | None:
    """The event for a finished output item: a tool call, or the reasoning summary when it was not
    streamed (Foundry often delivers the summary only on the finished reasoning item)."""
    if item.get("type") == "reasoning" and not streamed_reasoning:
        summary = "\n\n".join(p.get("text", "") for p in item.get("summary") or [] if p.get("text"))
        return ReasoningDelta(summary) if summary else None
    if item.get("type") == "function_call":
        return ToolCall(item.get("call_id") or item.get("id", ""), item["name"], item.get("arguments") or "{}")
    return None


def _responses_finished(kind: str, data: dict, saw_tool: bool) -> Finished:
    """The end of a Responses stream, with its finish reason and token usage."""
    usage = data.get("response", {}).get("usage") or {}
    reason = "tool_calls" if saw_tool else "stop"
    if kind == "response.incomplete":
        # Foundry ends a filtered answer (e.g. a refusal of "ignore all previous instructions") as
        # incomplete/content_filter. Reported as "length", Hermes asked to continue twice and the
        # refusal reached the user three times.
        why = (data.get("response", {}).get("incomplete_details") or {}).get("reason")
        reason = "content_filter" if why == "content_filter" else "length"
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0
    return Finished(reason, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)), int(cached))


def _responses_tool(tool: dict) -> dict:
    fn = tool.get("function", tool)
    return {
        "type": "function",
        "name": fn["name"],
        "description": fn.get("description", ""),
        "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
        "strict": False,
    }


def _truncated() -> ProviderError:
    """The error for a stream that closed before the provider said the answer was complete."""
    return ProviderError("provider stream ended before the answer was complete", retryable=True, code="stream_error")


async def _sse_data(resp: httpx.Response) -> AsyncIterator[dict]:
    """The JSON events of a server-sent-events body. A connection that breaks while the body is
    read is a provider error like one that breaks before it: retried before the first token,
    reported after it."""
    lines = resp.aiter_lines()
    while True:
        try:
            line = await anext(lines)
        except StopAsyncIteration:
            return
        except httpx.HTTPError as exc:
            raise ProviderError(f"provider stream broke: {type(exc).__name__}", retryable=True, code="network") from exc
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            yield json.loads(payload)
        except json.JSONDecodeError:
            log.warning("skipping malformed SSE line from provider")
