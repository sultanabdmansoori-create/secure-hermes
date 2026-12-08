"""One OpenTelemetry trace per turn (architecture §F "Tracing", ADR-38). Content-free.

A Hermes turn is several model calls (one per tool step). The gateway groups them by turn: calls
whose conversation is the same up to and including the last user message belong to one turn, and
get one root span ``turn``. Under it each model call is a span ``model_call`` whose children are
the gateway's states (RECEIVED, ATTACHMENTS_READ, SANITIZED, EGRESS_CHECKED, STREAMING, ...) as
the audit store checkpoints them, plus the calls to the local models (``local.classify``,
``local.answer``, ``local.vision``) with their timings. A ``traceparent`` header from the client is
honoured, so a caller that traces can join.

Attributes are levels, decisions, counts, model ids, token counts, durations and codes, never text:
:data:`ALLOWED_ATTRIBUTES` is an allowlist and anything else is dropped before a span sees it.
Telemetry never blocks traffic: every hook swallows its own errors.

Export: OTLP over HTTP to ``SH_OTEL_ENDPOINT`` (an OpenTelemetry Collector, which forwards to
Tempo). Without it tracing is off and costs nothing.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field

from opentelemetry import trace
from opentelemetry.propagate import extract
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

log = logging.getLogger(__name__)

# The model call the current task is working for: set by the gateway, read by the local-model
# clients so their calls become children of the right span.
current_request: contextvars.ContextVar[str | None] = contextvars.ContextVar("sh_current_request", default=None)

ALLOWED_ATTRIBUTES = frozenset(
    {
        "sh.request_id",
        "sh.turn_calls",
        "sh.tool_iteration",
        "sh.level",
        "sh.level_source",
        "sh.profile",
        "sh.decision",
        "sh.reason",
        "sh.lane",
        "sh.model_id",
        "sh.error_code",
        "sh.state",
        "sh.duration_ms",
        "sh.stage",
        "sh.outcome",
        "sh.tool_calls",
        "sh.release_id",
        "sh.policy_version",
        "gen_ai.request.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.cache_read_tokens",
    }
)
_FIELD_ATTRIBUTES = {
    "level": "sh.level",
    "level_source": "sh.level_source",
    "profile": "sh.profile",
    "decision": "sh.decision",
    "reason": "sh.reason",
    "model_id": "sh.model_id",
}
_TERMINAL = ("DONE", "BLOCKED", "FAILED", "LOCAL_DONE", "CRASHED")
_ERRORS = ("BLOCKED", "FAILED", "CRASHED")


def clean(attributes: dict) -> dict:
    """Only allowlisted keys with scalar values: the guarantee that no text reaches a span."""
    return {
        k: v
        for k, v in attributes.items()
        if k in ALLOWED_ATTRIBUTES and isinstance(v, str | int | float | bool) and v is not None
    }


def turn_key(session_id: str, messages) -> str:
    """Which turn a model call belongs to: the session and the conversation up to and including
    the last user message (later messages are the agent's own tool steps)."""
    msgs = messages if isinstance(messages, list) else []
    last_user = max((i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "user"), default=-1)
    head = json.dumps(msgs[: last_user + 1], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(f"{session_id}\n{head}".encode()).hexdigest()


def tool_iteration(messages) -> int:
    """How many tool results follow the last user message (0 for the turn's first call)."""
    msgs = messages if isinstance(messages, list) else []
    n = 0
    for m in reversed(msgs):
        if not isinstance(m, dict):
            continue
        if m.get("role") == "user":
            break
        n += m.get("role") == "tool"
    return n


@dataclass
class _Turn:
    span: Span
    seen: float
    calls: int = 0


@dataclass
class _Call:
    span: Span
    key: str
    state: Span | None = None
    tool_calls: int = 0
    attrs: dict = field(default_factory=dict)


class TurnTracer:
    """Builds the per-turn traces from the gateway's checkpoints (see the module docstring)."""

    def __init__(self, provider: TracerProvider | None = None, idle_s: float = 300.0):
        self.provider = provider
        self._tracer = provider.get_tracer("secure_hermes") if provider is not None else None
        self._idle_s = idle_s
        self._turns: dict[str, _Turn] = {}
        self._calls: dict[str, _Call] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_endpoint(cls, endpoint: str | None, release_id: str = "dev") -> TurnTracer:
        """OTLP/HTTP export to ``endpoint`` (``http://collector:4318``), or tracing off."""
        if not endpoint:
            return cls()
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces", timeout=5)
        return cls.with_exporter(exporter, release_id, batch=True)

    @classmethod
    def with_exporter(cls, exporter: SpanExporter, release_id: str = "dev", *, batch: bool = False) -> TurnTracer:
        """A tracer that sends every finished span to ``exporter`` (tests use an in-memory one)."""
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor

        resource = Resource.create({"service.name": "sh-gateway", "service.version": release_id})
        provider = TracerProvider(resource=resource)
        provider.add_span_processor(BatchSpanProcessor(exporter) if batch else SimpleSpanProcessor(exporter))
        return cls(provider)

    @property
    def enabled(self) -> bool:
        """Whether spans are recorded (an exporter is configured)."""
        return self._tracer is not None

    # ------------------------------------------------------------------ hooks (never raise)

    def begin(self, request_id: str, session_id: str, messages, headers: dict | None = None, **attrs) -> None:
        """A model call arrives: find or open its turn's root span and open the call's span."""
        if self._tracer is None:
            return
        try:
            self._begin(request_id, session_id, messages, headers, attrs)
        except Exception:
            log.debug("tracing: begin failed", exc_info=True)

    def _begin(self, request_id: str, session_id: str, messages, headers: dict | None, attrs: dict) -> None:
        assert self._tracer is not None
        key = turn_key(session_id, messages)
        now = time.monotonic()
        with self._lock:
            self._sweep(now)
            turn = self._turns.get(key)
            if turn is None:
                parent = extract(headers or {})
                span = self._tracer.start_span("turn", context=parent, kind=SpanKind.SERVER)
                turn = self._turns[key] = _Turn(span, now)
            turn.seen, turn.calls = now, turn.calls + 1
            turn.span.set_attribute("sh.turn_calls", turn.calls)
            ctx = trace.set_span_in_context(turn.span)
            span = self._tracer.start_span(
                "model_call",
                context=ctx,
                kind=SpanKind.INTERNAL,
                attributes=clean({"sh.request_id": request_id, "sh.tool_iteration": tool_iteration(messages), **attrs}),
            )
            self._calls[request_id] = _Call(span, key)

    def on_checkpoint(self, request_id: str, state: str, duration_ms, error_code, fields: dict) -> None:
        """The audit store recorded a state: close the previous state's span and open this one."""
        if self._tracer is None:
            return
        try:
            self._on_checkpoint(request_id, state, duration_ms, error_code, fields)
        except Exception:
            log.debug("tracing: checkpoint failed", exc_info=True)

    def _on_checkpoint(self, request_id: str, state: str, duration_ms, error_code, fields: dict) -> None:
        assert self._tracer is not None
        with self._lock:
            call = self._calls.get(request_id)
            if call is None:
                return
            if call.state is not None:
                call.state.end()
                call.state = None
            attrs = {_FIELD_ATTRIBUTES[k]: v for k, v in fields.items() if k in _FIELD_ATTRIBUTES}
            if error_code:
                attrs["sh.error_code"] = error_code
            if duration_ms is not None:
                attrs["sh.duration_ms"] = float(duration_ms)
            call.span.set_attributes(clean(attrs))
            if state not in _TERMINAL:
                ctx = trace.set_span_in_context(call.span)
                call.state = self._tracer.start_span(state, context=ctx, attributes=clean({"sh.state": state}))
                return
            self._calls.pop(request_id, None)
            call.span.set_attribute("sh.state", state)
            call.span.set_attribute("sh.tool_calls", call.tool_calls)
            if state in _ERRORS:
                call.span.set_status(Status(StatusCode.ERROR, error_code or state))
            call.span.end()
            turn = self._turns.get(call.key)
            # The turn ends with a call that asked for no tool (the answer) or failed.
            if turn is not None and (call.tool_calls == 0 or state in _ERRORS):
                if state in _ERRORS:
                    turn.span.set_status(Status(StatusCode.ERROR, error_code or state))
                turn.span.end()
                self._turns.pop(call.key, None)

    def tool_call(self, request_id: str) -> None:
        """The model asked for a tool: the turn goes on after this call."""
        with self._lock:
            call = self._calls.get(request_id)
            if call is not None:
                call.tool_calls += 1

    def usage(self, request_id: str, model: str, input_tokens: int, output_tokens: int) -> None:
        """Token counts of a finished call."""
        with self._lock:
            call = self._calls.get(request_id)
            if call is not None:
                call.span.set_attributes(
                    clean(
                        {
                            "gen_ai.request.model": model,
                            "gen_ai.usage.input_tokens": int(input_tokens),
                            "gen_ai.usage.output_tokens": int(output_tokens),
                        }
                    )
                )

    def stage(self, name: str, started_ns: int, ended_ns: int, **attrs) -> None:
        """A finished local-model call of the current request (``current_request``), as a child span."""
        if self._tracer is None:
            return
        request_id = current_request.get()
        try:
            with self._lock:
                call = self._calls.get(request_id) if request_id else None
                if call is None:
                    return
                parent = call.state or call.span
                span = self._tracer.start_span(
                    name,
                    context=trace.set_span_in_context(parent),
                    kind=SpanKind.CLIENT,
                    start_time=started_ns,
                    attributes=clean(attrs),
                )
                if attrs.get("sh.outcome") == "error":
                    span.set_status(Status(StatusCode.ERROR))
                span.end(end_time=ended_ns)
        except Exception:
            log.debug("tracing: stage failed", exc_info=True)

    def _sweep(self, now: float) -> None:
        """End turns nobody continued (an agent that stopped, a client that left)."""
        for key, turn in list(self._turns.items()):
            if now - turn.seen > self._idle_s:
                turn.span.end()
                del self._turns[key]

    def shutdown(self) -> None:
        """End what is open and flush the exporter (gateway shutdown)."""
        with self._lock:
            for call in self._calls.values():
                if call.state is not None:
                    call.state.end()
                call.span.end()
            for turn in self._turns.values():
                turn.span.end()
            self._calls.clear()
            self._turns.clear()
        if self.provider is not None:
            self.provider.shutdown()
