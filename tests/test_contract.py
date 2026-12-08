"""Contract tests (architecture §J CI, gate G1): the gateway's /v1/chat/completions answers are
valid OpenAI Chat Completions responses.

Hermes Agent and Open WebUI read the gateway with OpenAI clients, so a field the API requires that
the gateway leaves out, or a value outside one of its enums, breaks them. Every answer shape is
checked against tests/schemas/openai_chat_completions.schema.json (vendored from OpenAI's OpenAPI
document; the openai package is not a dependency): a plain answer, a tool call, each SSE chunk of a
streamed answer and of a streamed tool call, the usage chunk, and the error bodies. The app runs
in process with conftest's fakes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from secure_hermes.egress import Finished, ProviderError, TextDelta, ToolCall
from secure_hermes.local_model import LocalModelUnavailable

from .conftest import chat, headers, set_policy

SCHEMA = json.loads((Path(__file__).parent / "schemas" / "openai_chat_completions.schema.json").read_text())
MEMO = (
    "Memo: Oryx Gate Facilities won at AED 58,405,000 against Desert Pearl Systems at AED 61,200,000. "
    "Aisha Al Suwaidi approved it on 27 July 2027.\n\nQuestion: who won?"
)
TOOLS = [{"type": "function", "function": {"name": "session_search", "parameters": {"type": "object"}}}]
# GatewayError.body() (secure_hermes/gateway.py) has no "param", which the API's Error object
# requires (null when no parameter is at fault). When it does, the strict xfail below fails: remove
# the mark and the filter on NO_PARAM_PROBLEM.
NO_PARAM = pytest.mark.xfail(strict=True, reason="GatewayError.body() lacks error.param")
NO_PARAM_PROBLEM = "error: 'param' is a required property"


def problems(instance, definition: str) -> list[str]:
    """Every way ``instance`` breaks the schema's ``definition``, as "path: message" lines."""
    validator = Draft202012Validator({**SCHEMA, "$ref": f"#/$defs/{definition}"})
    return [f"{'/'.join(map(str, e.absolute_path)) or '.'}: {e.message}" for e in validator.iter_errors(instance)]


async def stream_events(client, body: dict) -> list[str]:
    """The ``data:`` payloads of a streamed answer, in order."""
    async with client.stream("POST", "/v1/chat/completions", json=body, headers=headers()) as r:
        assert r.status_code == 200, await r.aread()
        return [ln[len("data: ") :] async for ln in r.aiter_lines() if ln.startswith("data: ")]


def test_the_schema_is_a_valid_schema_that_rejects_a_broken_answer():
    Draft202012Validator.check_schema(SCHEMA)
    assert problems({"object": "chat.completion"}, "ChatCompletion")
    choice = {"index": 0, "message": {"role": "assistant", "content": "x", "refusal": None}, "logprobs": None}
    assert problems({**choice, "finish_reason": "done"}, "ChatCompletion/properties/choices/items")
    assert problems({"error": {"message": "x"}}, "ErrorResponse")


async def test_a_masked_cloud_answer(client, fakes):
    _, _, egress = fakes
    egress.script = [TextDelta("Winner: [ORG_1]."), Finished("stop", 40, 5)]
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "cloud"
    assert problems(r.json(), "ChatCompletion") == []


async def test_a_local_answer(client, fakes):
    _, local, _ = fakes
    local.assess_error = LocalModelUnavailable("down")  # fails closed to the local lane
    r = await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    assert problems(r.json(), "ChatCompletion") == []


async def test_a_tool_call_answer(client, fakes):
    _, _, egress = fakes
    egress.script = [ToolCall("c1", "session_search", '{"query": "[PERSON_1]"}'), Finished("tool_calls", 5, 5)]
    r = await client.post("/v1/chat/completions", json=chat(MEMO, tools=TOOLS), headers=headers())
    body = r.json()
    assert r.status_code == 200 and body["choices"][0]["message"]["tool_calls"]
    assert problems(body, "ChatCompletion") == []


async def test_each_chunk_of_a_streamed_answer(client, fakes):
    _, _, egress = fakes
    egress.script = [TextDelta("Winner: [OR"), TextDelta("G_1] at [AMOUNT_1]."), Finished("stop", 40, 9)]
    events = await stream_events(client, chat(MEMO, stream=True, stream_options={"include_usage": True}))
    assert events[-1] == "[DONE]"
    chunks = [json.loads(e) for e in events[:-1]]
    assert chunks[-1]["usage"] and chunks[-1]["choices"] == []  # the usage chunk was asked for
    for chunk in chunks:
        assert problems(chunk, "ChatCompletionChunk") == [], chunk


async def test_each_chunk_of_a_streamed_tool_call(client, fakes):
    _, _, egress = fakes
    egress.script = [ToolCall("c1", "session_search", '{"query": "[PERSON_1]"}'), Finished("tool_calls", 5, 5)]
    events = await stream_events(client, chat(MEMO, stream=True, tools=TOOLS))
    chunks = [json.loads(e) for e in events[:-1]]
    assert any(c["choices"] and c["choices"][0]["delta"].get("tool_calls") for c in chunks)
    for chunk in chunks:
        assert problems(chunk, "ChatCompletionChunk") == [], chunk


async def test_an_error_in_the_middle_of_a_stream(client, fakes):
    _, _, egress = fakes
    egress.script = [TextDelta("Partial "), TextDelta("answer"), Finished("stop", 1, 1)]
    egress.error_after_first = ProviderError("reset", code="stream_error")
    events = await stream_events(client, chat(MEMO, stream=True))
    error = json.loads(events[-2])
    assert events[-1] == "[DONE]" and error["error"]["code"] == "stream_error"
    assert problems(error, "ErrorResponse") == []


async def _unauthorised(client, fakes, config_dir):
    return await client.post("/v1/chat/completions", json=chat("hi"), headers={"X-SH-Session": "s"})


async def _not_json(client, fakes, config_dir):
    return await client.post("/v1/chat/completions", content=b"not json", headers=headers())


async def _too_large(client, fakes, config_dir):
    set_policy(config_dir, max_input_tokens=50)
    return await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())


async def _local_lane_down(client, fakes, config_dir):
    _, local, _ = fakes
    local.assess_error = local.answer_error = LocalModelUnavailable("down")
    return await client.post("/v1/chat/completions", json=chat(MEMO), headers=headers())


@pytest.mark.parametrize(
    "send, status",
    [(_unauthorised, 401), (_not_json, 400), (_too_large, 413), (_local_lane_down, 503)],
    ids=["unauthorised", "not-json", "too-large", "local-lane-down"],
)
async def test_an_error_body(client, fakes, config_dir, send, status):
    r = await send(client, fakes, config_dir)
    assert r.status_code == status
    assert [p for p in problems(r.json(), "ErrorResponse") if p != NO_PARAM_PROBLEM] == []


@NO_PARAM
async def test_an_error_body_has_every_field_the_api_requires(client, fakes, config_dir):
    r = await _unauthorised(client, fakes, config_dir)
    assert problems(r.json(), "ErrorResponse") == []
