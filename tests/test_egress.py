"""Egress transports against mocked HTTP (respx): parsing, retries and route fallback."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from secure_hermes.config import AzureEndpoint
from secure_hermes.egress import (
    SURROGATE_CONTRACT,
    CloudEgress,
    EgressFailed,
    Finished,
    ReasoningDelta,
    RouteSelected,
    TextDelta,
    ToolCall,
    to_responses_input,
)

from .conftest import CLOUD_MODELS

BASE = "https://foundry.test"
RESPONSES = f"{BASE}/openai/v1/responses"
CHAT = f"{BASE}/openai/deployments/secondary/chat/completions"


def sse(*events: dict) -> bytes:
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode() + b"data: [DONE]\n\n"


RESP_OK = sse(
    {"type": "response.created"},
    {"type": "response.output_text.delta", "delta": "Hello "},
    {"type": "response.output_text.delta", "delta": "[PERSON_1]"},
    {"type": "response.completed", "response": {"usage": {"input_tokens": 50, "output_tokens": 7}}},
)
CHAT_TOOL = sse(
    {"choices": [], "prompt_filter_results": []},
    {
        "choices": [
            {
                "index": 0,
                "delta": {
                    "tool_calls": [{"index": 0, "id": "c1", "function": {"name": "read_file", "arguments": '{"pa'}}]
                },
            }
        ]
    },
    {
        "choices": [
            {
                "index": 0,
                "delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'th": "x"}'}}]},
                "finish_reason": "tool_calls",
            }
        ]
    },
    {"choices": [], "usage": {"prompt_tokens": 40, "completion_tokens": 9}},
)


def egress() -> CloudEgress:
    return CloudEgress(AzureEndpoint(BASE, "k", "2024-10-21"), CLOUD_MODELS, backoff_s=(0.0, 0.0), first_token_s=2)


async def collect(eg: CloudEgress, tools=None):
    return [e async for e in eg.stream([{"role": "user", "content": "hi"}], tools, 100)]


@respx.mock
async def test_responses_transport_parses_text_and_usage():
    route = respx.post(RESPONSES).mock(return_value=httpx.Response(200, content=RESP_OK))
    events = await collect(egress())
    assert isinstance(events[0], RouteSelected) and events[0].model.name == "primary"
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Hello ", "[PERSON_1]"]
    assert events[-1] == Finished("stop", 50, 7)
    sent = json.loads(route.calls[0].request.content)
    assert sent["instructions"] == SURROGATE_CONTRACT and sent["store"] is False
    assert route.calls[0].request.headers["api-key"] == "k"


@respx.mock
async def test_reasoning_summary_is_requested_and_streamed():
    stream = sse(
        {"type": "response.reasoning_summary_text.delta", "delta": "Compare "},
        {"type": "response.reasoning_summary_text.delta", "delta": "[ORG_1]."},
        {
            "type": "response.output_item.done",
            "item": {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Compare [ORG_1]."}]},
        },
        {"type": "response.output_text.delta", "delta": "Pick [ORG_1]."},
        {"type": "response.completed", "response": {"usage": {"input_tokens": 9, "output_tokens": 4}}},
    )
    route = respx.post(RESPONSES).mock(return_value=httpx.Response(200, content=stream))
    events = await collect(egress())
    assert json.loads(route.calls[0].request.content)["reasoning"] == {"effort": "low", "summary": "detailed"}
    # Streamed deltas win; the finished item's copy is not repeated.
    assert [e.text for e in events if isinstance(e, ReasoningDelta)] == ["Compare ", "[ORG_1]."]


@respx.mock
async def test_reasoning_summary_only_on_the_finished_item():
    stream = sse(
        {
            "type": "response.output_item.done",
            "item": {
                "type": "reasoning",
                "summary": [
                    {"type": "summary_text", "text": "**Plan**"},
                    {"type": "summary_text", "text": "Check [AMOUNT_1]."},
                ],
            },
        },
        {"type": "response.output_text.delta", "delta": "ok"},
        {"type": "response.completed", "response": {"usage": {}}},
    )
    respx.post(RESPONSES).mock(return_value=httpx.Response(200, content=stream))
    events = await collect(egress())
    assert [e.text for e in events if isinstance(e, ReasoningDelta)] == ["**Plan**\n\nCheck [AMOUNT_1]."]


@respx.mock
async def test_retry_then_fallback_to_chat_route_with_tool_call():
    respx.post(RESPONSES).mock(return_value=httpx.Response(429, json={"error": "busy"}))
    respx.post(url__startswith=CHAT).mock(return_value=httpx.Response(200, content=CHAT_TOOL))
    events = await collect(egress(), tools=[{"type": "function", "function": {"name": "read_file"}}])
    assert respx.calls.call_count == 4  # 3 attempts on the primary (1 + 2 retries), then the secondary
    assert events[0].model.name == "secondary" and events[0].attempts == 1
    assert ToolCall("c1", "read_file", '{"path": "x"}') in events
    assert events[-1] == Finished("tool_calls", 40, 9)


@respx.mock
async def test_non_retryable_error_skips_to_next_route_then_fails():
    respx.post(RESPONSES).mock(return_value=httpx.Response(400, text='{"error":{"code":"content_filter"}}'))
    respx.post(url__startswith=CHAT).mock(return_value=httpx.Response(500))
    with pytest.raises(EgressFailed):
        await collect(egress())
    assert respx.calls.call_count == 1 + 3  # a 400 is not retried; 500s are


@respx.mock
async def test_network_error_is_retryable():
    respx.post(RESPONSES).mock(side_effect=[httpx.ConnectError("boom"), httpx.Response(200, content=RESP_OK)])
    events = await collect(egress())
    assert events[0].attempts == 2


def test_responses_input_conversion():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "q"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "function": {"name": "f", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "result"},
    ]
    instructions, items = to_responses_input(msgs)
    assert instructions == "sys"
    assert items == [
        {"role": "user", "content": "q"},
        {"type": "function_call", "call_id": "c1", "name": "f", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": "result"},
    ]
