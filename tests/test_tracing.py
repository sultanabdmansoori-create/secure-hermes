"""One OpenTelemetry trace per turn (architecture §F "Tracing", ADR-38): spans for the turn, each
model call and each gateway state; attributes are levels, counts, model ids, tokens and durations,
never text."""

from __future__ import annotations

import contextlib
import json

import httpx
import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from secure_hermes.app import create_app
from secure_hermes.config import load_settings
from secure_hermes.egress import Finished, TextDelta, ToolCall
from secure_hermes.tracing import ALLOWED_ATTRIBUTES, TurnTracer, clean, tool_iteration, turn_key

from .conftest import chat, headers

MEMO = "Memo: Khalid Al Mansoori approved AED 4,200,000 for Project Falcon with Oryx Gate on 3 March 2026."
TOOLS = [
    {
        "type": "function",
        "function": {"name": "read_file", "description": "Read a file", "parameters": {"type": "object"}},
    }
]


@pytest.fixture
def traced(gateway):
    exporter = InMemorySpanExporter()
    gateway.tracer = TurnTracer.with_exporter(exporter)
    return gateway, exporter


@contextlib.asynccontextmanager
async def running(gateway):
    """One gateway process for the test; its shutdown flushes the spans still open."""
    app = create_app(gateway)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://gw") as c:

        async def post(body: dict, extra: dict | None = None) -> httpx.Response:
            return await c.post("/v1/chat/completions", json=body, headers={**headers(), **(extra or {})})

        yield post


async def _post(gateway, body: dict, extra: dict | None = None) -> httpx.Response:
    async with running(gateway) as post:
        return await post(body, extra)


def by_name(spans, name: str) -> list:
    return [s for s in spans if s.name == name]


async def test_an_agent_turn_is_one_trace_with_a_span_per_call_and_state(traced, fakes):
    gateway, exporter = traced
    _, _, egress = fakes
    # First call: the model asks for a tool; second call (after the tool result): the answer.
    egress.script = [ToolCall("c1", "read_file", '{"path": "memo.txt"}'), Finished("tool_calls", 900, 40)]
    first = chat(MEMO, tools=TOOLS)
    async with running(gateway) as post:
        r1 = await post(first)
        assert r1.status_code == 200
        assert by_name(exporter.get_finished_spans(), "turn") == []  # the turn goes on after a tool call
        egress.script = [TextDelta("Oryx Gate won."), Finished("stop", 1200, 30)]
        call = r1.json()["choices"][0]["message"]["tool_calls"][0]
        second = {
            **first,
            "messages": [
                *first["messages"],
                {"role": "assistant", "content": None, "tool_calls": [call]},
                {"role": "tool", "tool_call_id": call["id"], "content": "The memo text."},
            ],
        }
        r2 = await post(second)
        assert r2.status_code == 200
        assert len(by_name(exporter.get_finished_spans(), "turn")) == 1  # ended by the answer, not shutdown
    spans = exporter.get_finished_spans()
    (turn,) = by_name(spans, "turn")
    calls = by_name(spans, "model_call")
    assert len(calls) == 2 and {s.context.trace_id for s in spans} == {turn.context.trace_id}
    assert all(c.parent.span_id == turn.context.span_id for c in calls)
    assert turn.attributes["sh.turn_calls"] == 2
    first_call, second_call = sorted(calls, key=lambda s: s.start_time)
    assert first_call.attributes["sh.tool_iteration"] == 0 and second_call.attributes["sh.tool_iteration"] == 1
    assert first_call.attributes["sh.tool_calls"] == 1 and second_call.attributes["sh.tool_calls"] == 0
    assert second_call.attributes["sh.level"] in ("CONFIDENTIAL", "SENSITIVE")
    assert second_call.attributes["sh.decision"] == "MASKED_EGRESS"
    assert second_call.attributes["gen_ai.usage.input_tokens"] == 1200
    assert second_call.attributes["sh.request_id"] == r2.headers["x-sh-request-id"]
    states = {s.name for s in spans if s.parent and s.parent.span_id == second_call.context.span_id}
    assert {"RECEIVED", "SANITIZED", "EGRESS_CHECKED", "STREAMING"} <= states


async def test_no_text_reaches_a_span(traced, fakes):
    gateway, exporter = traced
    _, _, egress = fakes
    egress.script = [TextDelta("[PERSON_1] approved [AMOUNT_1]."), Finished("stop", 10, 5)]
    await _post(gateway, chat(MEMO))
    dumped = json.dumps(
        [
            {"name": s.name, "attributes": dict(s.attributes), "events": [e.name for e in s.events]}
            for s in exporter.get_finished_spans()
        ]
    )
    for value in ("Khalid", "Mansoori", "4,200,000", "Falcon", "Oryx", "PERSON_1", "memo", "Memo"):
        assert value not in dumped
    for s in exporter.get_finished_spans():
        assert set(s.attributes) <= ALLOWED_ATTRIBUTES


async def test_a_local_only_turn_has_its_local_answer_span(traced):
    gateway, exporter = traced
    r = await _post(gateway, chat("[[SH-LABEL:SECRET]] The substation relay settings for the grid."))
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "local"
    spans = exporter.get_finished_spans()
    (call,) = by_name(spans, "model_call")
    assert call.attributes["sh.decision"] == "LOCAL_ONLY" and call.attributes["sh.state"] == "LOCAL_DONE"
    assert by_name(spans, "turn")[0].end_time is not None


async def test_a_traceparent_from_the_client_is_joined(traced):
    gateway, exporter = traced
    parent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    await _post(gateway, chat("What is the capital of France?"), {"traceparent": parent})
    (turn,) = by_name(exporter.get_finished_spans(), "turn")
    assert format(turn.context.trace_id, "032x") == "0af7651916cd43dd8448eb211c80319c"
    assert format(turn.parent.span_id, "016x") == "b7ad6b7169203331"


async def test_a_refused_call_ends_its_turn_with_an_error(traced):
    gateway, exporter = traced
    r = await _post(gateway, chat("x" * 400_000))
    assert r.status_code == 413
    spans = exporter.get_finished_spans()
    (call,) = by_name(spans, "model_call")
    assert call.status.status_code.name == "ERROR" and call.attributes["sh.state"] == "BLOCKED"
    assert by_name(spans, "turn")[0].status.status_code.name == "ERROR"


async def test_tracing_is_off_without_an_endpoint_and_never_breaks_a_turn(gateway, monkeypatch, tmp_path):
    assert not gateway.tracer.enabled

    class Broken(TurnTracer):
        def _on_checkpoint(self, *a, **k):
            raise RuntimeError("collector down")

    async with running(gateway) as post:
        assert (await post(chat(MEMO))).status_code == 200
        gateway.tracer = Broken.with_exporter(InMemorySpanExporter())
        assert (await post(chat(MEMO))).status_code == 200  # telemetry loss never blocks traffic
    monkeypatch.setenv("SH_OFFLINE", "1")
    monkeypatch.setenv("SH_GATEWAY_KEYS", "k1")
    monkeypatch.setenv("SH_OTEL_ENDPOINT", "http://127.0.0.1:4318")
    assert load_settings(env_file=tmp_path / "none.env").otel_endpoint == "http://127.0.0.1:4318"


def test_turn_grouping_and_attribute_allowlist():
    q = [{"role": "system", "content": "s"}, {"role": "user", "content": "Q"}]
    step = [*q, {"role": "assistant", "content": None}, {"role": "tool", "content": "r"}]
    assert turn_key("s1", q) == turn_key("s1", step) != turn_key("s2", q)
    assert turn_key("s1", [*step, {"role": "user", "content": "next"}]) != turn_key("s1", q)
    assert tool_iteration(q) == 0 and tool_iteration(step) == 1
    assert clean({"sh.level": "SECRET", "content": "Khalid", "sh.reason": None, "sh.model_id": ["x"]}) == {
        "sh.level": "SECRET"
    }
