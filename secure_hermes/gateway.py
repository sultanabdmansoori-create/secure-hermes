"""The request state machine (architecture §F): the only code that can authorise egress.

    RECEIVED -> SANITIZED -> EGRESS_CHECKED -> STREAMING -> DONE        (cloud lane)
                        \\-> LOCAL_ANSWERING -> LOCAL_DONE              (local-only lane)
    any state -> BLOCKED | FAILED

Each transition is checkpointed (content-free) with its audit event. Models only *propose*
levels, spans and tool calls; this module and the policy decide. Every error path ends local or
blocked, never in pass-through.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from .attachments.service import DocumentService, render
from .attachments.types import AttachmentError
from .attachments.vision import ImageReader
from .audit import TERMINAL_STATES, AuditStore
from .config import Settings
from .device_model import DeviceModel
from .egress import (
    CloudEgress,
    EgressFailed,
    Finished,
    ProviderError,
    ReasoningDelta,
    RouteSelected,
    TextDelta,
    ToolCall,
)
from .guard import EgressGuard
from .levels import Level
from .local_model import LocalModel, LocalModelFiltered, LocalModelInvalid, LocalModelUnavailable
from .masking import TOKEN_RE
from .metrics import Metrics
from .policy import Decision, Policy
from .restore import RestoreStats, StreamRestorer, restore_loose, restore_tool_arguments
from .sanitizer.ner import DetectorUnavailable
from .sanitizer.pipeline import Sanitizer, SanitizeResult, user_asked_local_only, without_local_only_marker
from .sanitizer.segments import MessageFormatError, new_content_start
from .textnorm import estimate_tokens, norm
from .tracing import TurnTracer, current_request
from .vault import SessionVault, VaultError, VaultStore

log = logging.getLogger(__name__)


class GatewayError(Exception):
    """An OpenAI-style error that Hermes shows to the user unchanged."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        type_: str = "policy_block",
        retryable: bool = False,
        request_id: str | None = None,
    ):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.type, self.retryable, self.request_id = type_, retryable, request_id

    def body(self) -> dict:
        """The OpenAI-style error body Hermes shows to the user."""
        return {
            "error": {
                "type": self.type,
                "code": self.code,
                "retryable": self.retryable,
                "request_id": self.request_id,
                "message": self.message,
                "param": None,  # the OpenAI Error object requires it; no parameter is at fault
            }
        }


# ---------------------------------------------------------------- events the HTTP layer renders


@dataclass
class TextOut:
    """Restored answer text, ready for the client."""

    text: str


@dataclass
class ReasonOut:
    """Restored reasoning summary text (shown as the model's thinking)."""

    text: str


class _FailClosed(Exception):
    """The sanitizer could not vouch for a masked payload: the turn goes to the local lane."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class ToolOut:
    """A tool call the model proposed, with its arguments restored, authorised by policy."""

    id: str
    name: str
    arguments: str


@dataclass
class Done:
    """End of an answer: finish reason, the model that answered, its lane and token counts."""

    finish_reason: str
    model: str
    lane: str
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class StreamFailed:
    """The cloud stream failed after its first token; nothing is retried (it could duplicate output)."""

    code: str
    message: str


@dataclass
class PreparedTurn:
    """A model call that passed validation, sanitizing and the guard, ready to answer on its lane."""

    request_id: str
    session_id: str
    vault: SessionVault
    level: Level
    lane: str  # "cloud" or "local"
    reason: str
    original_messages: list[dict]
    tools: list[dict] | None
    max_tokens: int
    outbound: list[dict] | None = None
    final: bool = False  # last call of a turn at the tool limit: answer now, no more tool calls
    workspace_scope: str | None = None  # "users/<id>": a signed-in user's folder (ADR-32)
    on_device: bool = False  # a Sovereign turn answered by the on-device model (ADR-33)
    cloud_model: str = ""  # the cloud route that started to answer, once one has
    egress_started: bool = False  # the masked payload was handed to the cloud egress
    stats: RestoreStats = field(default_factory=RestoreStats)
    started: float = field(default_factory=time.perf_counter)


def retry_key(messages) -> str:
    """The turn id of a call that names none: a digest of its exact message list (content-free)."""
    text = json.dumps(messages if isinstance(messages, list) else [], sort_keys=True, ensure_ascii=False, default=str)
    return "auto:" + hashlib.sha256(text.encode()).hexdigest()[:32]


def payload_digest(outbound: list[dict], tools: list[dict] | None) -> str:
    """SHA-256 of exactly what is cleared to leave (masked messages and tools), for the checkpoint."""
    body = json.dumps({"messages": outbound, "tools": tools or []}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def new_request_id() -> str:
    """Time-ordered id: millisecond timestamp + random suffix (UUIDv7-like, sortable)."""
    return f"{int(time.time() * 1000):012x}{secrets.token_hex(5)}"


class Gateway:
    """The privacy gateway: decides each model call (prepare), then answers it on its lane (execute)."""

    def __init__(
        self,
        settings: Settings,
        policy: Policy,
        sanitizer: Sanitizer,
        guard: EgressGuard,
        egress: CloudEgress,
        local: LocalModel,
        vaults: VaultStore,
        audit: AuditStore,
        documents: DocumentService | None = None,
        device: DeviceModel | None = None,
    ):
        self.settings = settings
        self.documents = documents
        # The on-device model (SH_DEVICE_MODEL_URL, ADR-33): it answers Sovereign turns, which then
        # make no call off this machine. Their images are read by the device model when it has a
        # vision projector (SH_DEVICE_VISION=1), otherwise by local OCR: never by Core42's vision model.
        self.device = device
        device_reader = (
            ImageReader(device.vision_complete, device.model_name)
            if device is not None and settings.device_vision
            else ImageReader(_no_vision, "none")
        )
        self._device_documents = (
            DocumentService(documents.policy, device_reader, documents.transcriber, runtime=documents.runtime)
            if documents is not None and device is not None
            else None
        )
        self.policy = policy
        self.sanitizer = sanitizer
        self.guard = guard
        self.egress = egress
        self.local = local
        self.vaults = vaults
        self.audit = audit
        self._severe_hits: list[float] = []  # timestamps of high-severity guard hits
        self._kill_switch_tripped = False
        self._hits_lock = threading.Lock()  # the guard runs on worker threads (see _guard)
        self.metrics = Metrics()  # content-free counters for GET /metrics (ADR-34)
        # One OpenTelemetry trace per turn, built from the checkpoints (ADR-38); off unless the
        # composition root installs an exporting tracer.
        self.tracer = TurnTracer()
        audit.observers.append(lambda *a: self.tracer.on_checkpoint(*a))
        # Masked copies of what left, per session, in memory only (for the portal's privacy
        # receipt). They hold exactly what the cloud model already saw, and expire with the vault.
        self._sent: dict[str, deque] = {}
        # The cloud model's reasoning summaries, restored, per session and request (ADR-21). In
        # memory only, never audited (they hold real values), and they expire with the vault.
        self._thoughts: dict[str, dict[str, dict]] = {}

    # ---------------------------------------------------------------- phase 1: decide

    async def prepare(
        self,
        body: dict,
        session_id: str,
        turn_id: str | None,
        workspace_scope: str | None = None,
        trace_headers: dict | None = None,
    ) -> PreparedTurn:
        """Validate, sanitize and guard one model call; nothing has left the network yet.

        ``workspace_scope`` (``users/<id>``) confines the turn's file tools to one user's folder
        (ADR-32); it applies on both lanes. ``trace_headers`` may carry a W3C ``traceparent``.
        """
        turn = await self._prepare(body, session_id, turn_id, trace_headers)
        turn.workspace_scope = workspace_scope
        if workspace_scope and turn.outbound is not None:
            turn.vault.system_only = _system_only_tokens(turn.outbound, turn.original_messages, turn.vault)
        return turn

    async def _prepare(
        self, body: dict, session_id: str, turn_id: str | None, trace_headers: dict | None = None
    ) -> PreparedTurn:
        """Validate, sanitize and guard one model call; nothing has left the network yet.

        Steps: open the audit record, apply the tool-call limit, read attachments into text, check
        the input cap, sanitize (failing closed to the local lane), route by the policy decision,
        run the egress guard, and check the cap again on exactly what will leave. Raises
        GatewayError for a request that is refused.
        """
        request_id = new_request_id()
        doc = self.policy.current()
        # Without an X-SH-Turn header (Hermes and the portal send none), a call is identified by its
        # exact messages: a client's retry of a failed or interrupted call sends the same ones.
        turn_id = turn_id or retry_key(body.get("messages"))
        tools = _validate_tools(body.get("tools"), request_id)
        max_tokens = _max_tokens(body, doc.max_output_tokens)
        current_request.set(request_id)
        self.tracer.begin(
            request_id,
            session_id,
            body.get("messages"),
            trace_headers,
            **{"sh.release_id": self.settings.release_id, "sh.policy_version": doc.version},
        )
        self.audit.open_request(request_id, session_id, turn_id, self.settings.release_id, doc.version)
        self.audit.checkpoint(request_id, "RECEIVED")
        resumes = self._resumes(request_id, session_id, turn_id)

        final = self._at_tool_limit(request_id, body.get("messages"), tools, doc.max_tool_iterations)
        # Sovereign with an on-device model: from here on nothing about this turn leaves the machine.
        asked_sovereign = user_asked_local_only(body.get("messages"))
        on_device = self.device is not None and asked_sovereign
        if asked_sovereign and self.device is None and self.local.answers_at_cloud_provider:
            # No model on this machine can answer, and none elsewhere may (ADR-41): refuse now,
            # before an attachment is read or the turn is classified at a provider.
            raise self._block(
                request_id,
                503,
                "SH_LOCAL_ONLY_UNAVAILABLE",
                "This request is marked Sovereign, which needs the on-device model, and none is running. "
                "It was not read, classified or answered by any model, and nothing left this machine.",
            )
        messages = await self._read_attachments(request_id, body.get("messages"), on_device)
        # The cap is per model call, on either lane, and checked before any masking work: a
        # 500,000-character request used to run detection until the sanitize budget expired and
        # then went to the local model uncapped (adversarial test, 2026-11-12).
        self._check_cap(request_id, _text_tokens(messages) + estimate_tokens(json.dumps(tools or [])))

        vault, created = self.vaults.get_or_create(session_id)
        try:
            result = await self._sanitize(request_id, messages, vault, created, on_device)
        except _FailClosed as exc:
            return self._local_turn(
                request_id, session_id, vault, Level.SECRET, messages, tools, max_tokens, exc.reason, on_device
            )

        allowed_tools = None if final else self._allowed_tools(tools, result.level)
        if result.decision == Decision.LOCAL_ONLY:
            return self._local_turn(
                request_id,
                session_id,
                vault,
                result.level,
                messages,
                allowed_tools,
                max_tokens,
                result.reason,
                on_device,
            )
        if result.decision == Decision.BLOCK:
            raise self._block(
                request_id, 403, "SH_POLICY_BLOCK", "Policy blocks this request. Nothing was sent to the cloud model."
            )
        outbound, reason = await self._guard(request_id, result, vault)
        if outbound is None:
            return self._local_turn(
                request_id, session_id, vault, result.level, messages, allowed_tools, max_tokens, reason
            )
        if final:
            # The tools stay declared (the history refers to them) but tool_choice forbids new calls.
            allowed_tools = self._allowed_tools(tools, result.level)
        # Masking can lengthen the text a little: the cap again, on exactly what will leave.
        self._check_cap(
            request_id, estimate_tokens(json.dumps(outbound, ensure_ascii=False) + json.dumps(allowed_tools or []))
        )
        digest = payload_digest(outbound, allowed_tools)
        self.audit.checkpoint(request_id, "EGRESS_CHECKED", payload_sha256=digest)
        if resumes and resumes.get("payload_sha256"):
            # A retry re-masks with the session's fixed tokens: the payload should be byte-identical,
            # so the provider's prompt cache still hits (architecture §F "Retries").
            same = resumes["payload_sha256"] == digest
            self.audit.event("gateway", "request.payload_compared", request_id, {"identical": same})
        if final:
            outbound = [*outbound, {"role": "system", "content": _FINAL_CALL_NOTE.format(n=doc.max_tool_iterations)}]
        self._remember_sent(session_id, request_id, outbound)
        return PreparedTurn(
            request_id=request_id,
            session_id=session_id,
            vault=vault,
            level=result.level,
            lane="cloud",
            reason=reason,
            original_messages=messages,
            tools=allowed_tools,
            max_tokens=max_tokens,
            outbound=outbound,
            final=final,
        )

    def _resumes(self, request_id: str, session_id: str, turn_id: str | None) -> dict | None:
        """Link a retried turn to the attempt that crashed or failed (same session and turn id).

        Nothing is replayed from the old attempt: the pipeline is deterministic for a session (fixed
        tokens, same policy), so the retry redoes every step before egress and the audit shows the
        link; at EGRESS_CHECKED the two payload hashes are compared."""
        if not turn_id:
            return None
        prior = self.audit.interrupted_turn(session_id, turn_id)
        if prior is None or prior["request_id"] == request_id:
            return None
        self.audit.event(
            "gateway",
            "request.resumed",
            request_id,
            {"from": prior["request_id"], "error_code": prior["error_code"] or prior["state"]},
        )
        self.metrics.inc("sh_requests_resumed_total")
        return prior

    def _at_tool_limit(self, request_id: str, messages, tools: list[dict] | None, limit: int) -> bool:
        """Whether this is the last call of a turn at the tool limit; past the limit, a 422.

        At the limit the turn gets one last call without tools, so it ends with an answer rather
        than an error the user never sees: Hermes's streaming API drops agent errors, and in the
        portal on 2026-11-09 a looping turn ended as an empty answer. A client that still sends
        another round after that is refused.
        """
        iterations = _tool_iterations(messages or [])
        if iterations > limit:
            raise self._block(
                request_id,
                422,
                "SH_TOOL_LIMIT",
                f"This turn reached the limit of {limit} tool calls. This call was not sent to the cloud model.",
            )
        final = bool(tools) and iterations >= limit
        if final:
            self.audit.event("policy", "tool.limit_final_call", request_id, {"iterations": iterations})
        return final

    async def _read_attachments(self, request_id: str, messages, on_device: bool = False):
        """Images and files sent inside the messages become text here, before anything else (ADR-17).
        On the device lane (ADR-33) images are read on the device (its vision projector, or local OCR),
        never by the off-device vision model."""
        if self.documents is None or not _has_attachments(messages):
            return messages
        service = self._device_documents if on_device and self._device_documents is not None else self.documents
        t0 = time.perf_counter()
        try:
            messages = await self._attachments_to_text(messages, service)
        except AttachmentError as exc:
            raise self._block(
                request_id,
                exc.status,
                exc.code,
                f"{exc.message} Nothing was sent to the cloud model.",
                type_="invalid_request_error",
            ) from exc
        self.audit.checkpoint(request_id, "ATTACHMENTS_READ", (time.perf_counter() - t0) * 1000)
        return messages

    def _check_cap(self, request_id: str, size: int) -> None:
        """Refuse (413) a model call over the policy's input cap; never truncate silently."""
        cap = self.policy.current().max_input_tokens
        if size > cap:
            raise self._block(
                request_id,
                413,
                "SH_INPUT_TOO_LARGE",
                f"The request is about {size} tokens; the limit per model call is {cap}. "
                "Nothing was sent to the cloud model.",
            )

    async def _sanitize(
        self, request_id: str, messages, vault: SessionVault, created: bool, on_device: bool = False
    ) -> SanitizeResult:
        """The sanitizer within its time budget, audited. Raises _FailClosed when it cannot vouch for
        a masked payload, and GatewayError (400) for malformed messages. ``on_device``: a Sovereign
        turn for the on-device model, classified without the off-device classifier (ADR-33)."""
        t0 = time.perf_counter()
        try:
            result = await asyncio.wait_for(
                self.sanitizer.sanitize(messages, vault, new_session=created, sovereign=on_device),
                self.settings.sanitize_budget_s,
            )
        except MessageFormatError as exc:
            raise self._block(request_id, 400, "SH_BAD_MESSAGES", str(exc), type_="invalid_request_error") from exc
        except (TimeoutError, VaultError) as exc:
            # Sanitizer too slow or vault write failed: we cannot vouch for a masked payload.
            log.error("sanitize failed (%s): routing local-only", type(exc).__name__)
            vault.classify_all_next = True  # never classified: the next turn classifies all of it (ADR-27)
            raise _FailClosed("sanitize_timeout" if isinstance(exc, TimeoutError) else "vault_error") from exc
        if self._kill_switch_tripped and result.decision == Decision.MASKED_EGRESS:
            result.decision, result.reason = Decision.LOCAL_ONLY, "kill_switch"
        self.audit.checkpoint(
            request_id,
            "SANITIZED",
            (time.perf_counter() - t0) * 1000,
            level=result.level.name,
            level_source=result.level_source,
            profile=result.profile,
            decision=result.decision.value,
            reason=result.reason,
        )
        self.audit.span_stats(request_id, result.span_stats)
        return result

    async def _guard(
        self, request_id: str, result: SanitizeResult, vault: SessionVault
    ) -> tuple[list[dict] | None, str]:
        """The egress guard on a worker thread, within the sanitize budget. Its second detector pass
        takes as long as the first (hundreds of milliseconds on a long turn); on the event loop it
        held up every other request's stream for that time. A guard that does not finish in the
        budget has not cleared the payload, so the turn fails closed like a guard hit; so does a
        guard whose detector cannot run. The thread cannot be interrupted, so it is told the turn
        has moved on and stops at its next step without recording hits or re-masking."""
        abandoned = threading.Event()
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._guarded_payload, request_id, result, vault, abandoned),
                self.settings.sanitize_budget_s,
            )
        except TimeoutError:
            abandoned.set()
            log.error("egress guard exceeded its budget: routing local-only")
            self.audit.event("guard", "guard.timeout", request_id, {})
            return None, "guard_timeout"
        except DetectorUnavailable as exc:
            log.error("egress guard could not run its detector (%s): routing local-only", exc)
            self.audit.event("guard", "guard.unavailable", request_id, {})
            return None, "guard_unavailable"

    def _guarded_payload(
        self, request_id: str, result: SanitizeResult, vault: SessionVault, abandoned: threading.Event | None = None
    ) -> tuple[list[dict] | None, str]:
        """Run the egress guard; re-mask once; return the final payload or (None, reason)."""
        segs = result.segmented.segments
        for attempt in (1, 2):
            hits = self.guard.scan([s.masked for s in segs], vault, result.level)
            if abandoned is not None and abandoned.is_set():
                return None, "guard_timeout"  # the caller already routed the turn local
            if not hits:
                break
            severe = [h for h in hits if h.stage == "vault" or h.span_type in ("ID", "IBAN", "TRN", "ENCODED")]
            self.audit.event(
                "guard",
                "guard.hit",
                request_id,
                {
                    "attempt": attempt,
                    "count": len(hits),
                    "severe": len(severe),
                    "types": sorted({h.span_type for h in hits}),
                    "stages": sorted({h.stage for h in hits}),
                },
            )
            self.metrics.inc("sh_guard_hits_total", len(severe), severity="severe")
            self.metrics.inc("sh_guard_hits_total", len(hits) - len(severe), severity="other")
            if severe:
                self._record_severe_hit(request_id)
            if attempt == 2 or any(h.span is None for h in hits):
                return None, "guard_hit"
            extra: dict[int, list] = {}
            for h in hits:
                extra.setdefault(h.segment, []).append(h.span)
            self.sanitizer.remask(result, extra, vault)
        outbound, _tags = result.outbound_messages(vault)
        # Final assertion on the exact texts that will leave (rank tags included).
        final_texts = [_text_of(m.get("content")) for m in outbound]
        final_texts += [c["function"]["arguments"] for m in outbound for c in m.get("tool_calls") or []]
        if self.guard.vault_match(final_texts, vault):
            self.metrics.inc("sh_guard_hits_total", severity="severe")
            self._record_severe_hit(request_id)
            return None, "guard_hit_final"
        return outbound, "policy"

    async def _attachments_to_text(self, messages: list, service: DocumentService) -> list:
        """Replace image and file parts with the text the document service extracts (ADR-17)."""
        out = []
        for m in messages:
            content = m.get("content") if isinstance(m, dict) else None
            if not isinstance(content, list):
                out.append(m)
                continue
            parts: list = []
            for part in content:
                if isinstance(part, dict) and part.get("type") in _ATTACHMENT_PARTS:
                    name, data = _decode_attachment(part, len(parts) + 1)
                    att = await service.ingest_cached(name, data)
                    parts.append({"type": "text", "text": render(att)})
                else:
                    parts.append(part)
            out.append({**m, "content": parts})
        return out

    def _record_severe_hit(self, request_id: str) -> None:
        """Count a high-severity guard hit; enough of them within the window trip the kill switch."""
        doc, now = self.policy.current(), time.time()
        log.error("SECURITY: egress guard caught a high-severity value (request %s)", request_id)
        with self._hits_lock:  # two guards on two threads may hit at once
            self._severe_hits = [t for t in self._severe_hits if now - t < doc.kill_switch_window_s] + [now]
            hits = len(self._severe_hits)
            tripped_now = hits >= doc.kill_switch_hits and not self._kill_switch_tripped
            if tripped_now:
                self._kill_switch_tripped = True
        if tripped_now:
            self.metrics.inc("sh_kill_switch_trips_total")
            self.audit.event("guard", "kill_switch.tripped", request_id, {"hits_last_hour": hits})
            log.critical("SECURITY: kill switch tripped: all Confidential+ turns are local-only until reset")

    def _remember_sent(self, session_id: str, request_id: str, outbound: list[dict]) -> None:
        """Keep the masked new content of this turn (what the cloud model sees of it)."""
        start = new_content_start(outbound)
        shown = []
        if start > 0 and outbound[start - 1].get("role") == "assistant":
            # The model's previous step as it goes back out (re-masked): its text and tool calls.
            prev = outbound[start - 1]
            calls = [f"{c['function']['name']}({c['function']['arguments']})" for c in prev.get("tool_calls") or []]
            text = "\n".join(x for x in (_text_of(prev.get("content")), *calls) if x)
            if text:
                shown.append({"role": "assistant", "text": text})
        shown += [
            {"role": m["role"], "text": _text_of(m.get("content"))}
            for m in outbound[start:]
            if _text_of(m.get("content"))
        ]
        self._sent.setdefault(session_id, deque(maxlen=50)).append((request_id, shown))

    def session_receipts(self, session_id: str, since: float = 0.0) -> list[dict]:
        """Content-free records for a session's requests, plus the masked text that left."""
        sent = {
            rid: shown
            for sid, items in self._sent.items()
            if sid == session_id or sid.startswith(session_id + ".")
            for rid, shown in items
        }
        records = self.audit.session_requests(session_id, since)
        for r in records:
            r["sent_to_cloud"] = sent.get(r["request_id"])
        return records

    def session_thinking(self, session_id: str, since: float = 0.0) -> list[dict]:
        """The model's restored reasoning for a session's requests, oldest first, as it streams."""
        items = []
        for sid, by_req in self._thoughts.items():
            if sid != session_id and not sid.startswith(session_id + "."):
                continue
            vault = self.vaults.get(sid)
            for e in by_req.values():
                if e["ts"] >= since:
                    items.append({**e, "text": restore_loose(e["text"], vault.user_view()) if vault else e["text"]})
        return sorted(items, key=lambda e: e["ts"])

    def _think(self, turn: PreparedTurn, text: str = "", *, done: bool = False) -> None:
        by_req = self._thoughts.setdefault(turn.session_id, {})
        entry = by_req.get(turn.request_id)
        if entry is None:
            if not text:
                return
            entry = by_req[turn.request_id] = {
                "request_id": turn.request_id,
                "ts": time.time(),
                "text": "",
                "done": False,
            }
            while len(by_req) > 50:
                del by_req[next(iter(by_req))]
        entry["text"] += text
        entry["done"] = entry["done"] or done

    def fail_unexpected(self, request_id: str | None, code: str = "internal_error") -> bool:
        """End a request that a bug interrupted: FAILED with ``internal_error``, unless it already
        reached a terminal state. Without this its record reads as in flight until the next start.
        Returns whether it ended the request."""
        if not request_id:
            return False
        states = self.audit.states(request_id)
        if not states or states[-1] in TERMINAL_STATES:
            return False
        self.audit.checkpoint(request_id, "FAILED", error_code=code)
        return True

    def end_abandoned(self, turn: PreparedTurn) -> None:
        """End a turn whose client went away before the answer finished: FAILED with
        ``client_disconnected``. A no-op for a turn that reached its own terminal state, so it is
        safe to call whenever a response closes. If the masked payload had already gone to the
        cloud egress, the egress record is written here (usage unknown, so zero), because the
        stream's own end, which writes it, never came. That holds from the moment the request
        was posted, not only once a route answered: the first route is named until one has."""
        sent = turn.egress_started and turn.outbound is not None
        if not self.fail_unexpected(turn.request_id, "client_disconnected"):
            return
        self.audit.event("gateway", "client.disconnected", turn.request_id, {"after_egress": sent})
        if sent:
            self.audit.egress(
                turn.request_id,
                {"messages": turn.outbound, "tools": turn.tools},
                provider="azure-foundry",
                model=turn.cloud_model or self.egress.models[0].name,
                input_tokens=0,
                output_tokens=0,
                cost_usd=0.0,
                guard_result="pass",
                attempts=1,
            )

    @property
    def device_documents(self) -> DocumentService | None:
        """The document service of Sovereign turns: images are read by the on-device model or by
        local OCR, never by the off-device vision model. None without an on-device model."""
        return self._device_documents

    def prune_sent(self) -> None:
        """Drop receipts and reasoning of sessions whose vault has expired."""
        for sid in [s for s in self._sent if self.vaults.get(s) is None]:
            del self._sent[sid]
        for sid in [s for s in self._thoughts if self.vaults.get(s) is None]:
            del self._thoughts[sid]

    @property
    def kill_switch_tripped(self) -> bool:
        """Whether the automatic kill switch has tripped (Confidential+ turns go local until reset)."""
        return self._kill_switch_tripped

    def restore_kill_switch(self) -> bool:
        """At start-up: trip the kill switch again if the audit log shows it tripped and was never
        reset. A restart (or a crash) must not put the cloud lane back by itself: only the
        operator's reset does. Returns whether it is tripped."""
        last = self.audit.last_action(("kill_switch.tripped", "kill_switch.reset"))
        self._kill_switch_tripped = self._kill_switch_tripped or last == "kill_switch.tripped"
        return self._kill_switch_tripped

    def reset_kill_switch(self) -> None:
        """Operator reset of the automatic kill switch (audited); the severe-hit count starts again."""
        with self._hits_lock:
            self._kill_switch_tripped = False
            self._severe_hits.clear()
        self.audit.event("admin", "kill_switch.reset", None)

    def _local_turn(
        self, request_id, session_id, vault, level, messages, tools, max_tokens, reason, on_device=False
    ) -> PreparedTurn:
        """A turn for the local lane, with the checkpoint that records the decision and its reason."""
        self.audit.checkpoint(
            request_id, "LOCAL_ANSWERING", error_code=None, decision=Decision.LOCAL_ONLY.value, reason=reason
        )
        return PreparedTurn(
            request_id=request_id,
            session_id=session_id,
            vault=vault,
            level=level,
            lane="local",
            reason=reason,
            original_messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            on_device=on_device,
        )

    def _allowed_tools(self, tools: list[dict] | None, level: Level) -> list[dict] | None:
        if not tools:
            return None
        allowed = [t for t in tools if self.policy.allow_tool(t["function"]["name"], level)]
        return allowed or None

    def _block(
        self, request_id: str, status: int, code: str, message: str, *, type_: str = "policy_block"
    ) -> GatewayError:
        self.audit.checkpoint(request_id, "BLOCKED", error_code=code)
        return GatewayError(status, code, message, type_=type_, request_id=request_id)

    # ---------------------------------------------------------------- phase 2: answer

    async def execute(self, turn: PreparedTurn) -> AsyncIterator[TextOut | ToolOut | Done | StreamFailed]:
        """Answer a prepared turn on its lane. A cloud turn whose every route fails before the first
        token is answered by the local model instead."""
        current_request.set(turn.request_id)  # local-model spans attach to this call (ADR-38)
        if turn.lane == "cloud":
            try:
                async for ev in self._cloud(turn):
                    yield ev
                return
            except EgressFailed as exc:
                # Every route failed before its first token: nothing was received, so the local
                # model answers instead (§K "then local-only or an explicit error").
                log.warning("egress failed before any output, answering locally: %s", exc)
                self.audit.checkpoint(
                    turn.request_id,
                    "LOCAL_ANSWERING",
                    error_code=exc.code or "egress_failed",
                    decision=Decision.LOCAL_ONLY.value,
                    reason="provider_unavailable",
                )
                turn.lane, turn.reason = "local", "provider_unavailable"
        async for ev in self._local(turn):
            yield ev

    async def _cloud(self, turn: PreparedTurn):
        """Stream the cloud model's answer, restored. A provider failure before the first token
        raises EgressFailed (the caller answers locally); after it, the stream ends with an error."""
        assert turn.outbound is not None  # a cloud turn always carries its guarded payload
        state = _CloudStream(self, turn)
        handlers: dict[type, Callable[[Any], Iterator]] = {
            RouteSelected: state.route_selected,
            ReasoningDelta: state.reasoning,
            TextDelta: state.text,
            ToolCall: state.tool_call,
            Finished: state.finished,
        }
        turn.egress_started = True
        try:
            async for ev in self.egress.stream(
                turn.outbound, turn.tools, turn.max_tokens, tool_choice="none" if turn.final else None
            ):
                handler = handlers.get(type(ev))
                if handler is not None:
                    for out in handler(ev):
                        yield out
        except ProviderError as exc:
            if not state.started:
                raise EgressFailed(str(exc), code=exc.code) from exc
            # After the first token nothing is retried (it could duplicate output).
            self.audit.checkpoint(turn.request_id, "FAILED", error_code=exc.code or "provider_error")
            yield StreamFailed(exc.code or "provider_error", "The cloud model stopped mid-answer. Please retry.")

    def _truncated_call(self, turn: PreparedTurn, name: str) -> TextOut:
        """A tool call whose arguments were cut off at the output limit. Passed on, Hermes replaced
        them with {} and the turn ended with no file and no answer (e2e artifacts check, 2026-11-09:
        an HTML one-pager longer than the 1,024-token cap)."""
        self.audit.event("policy", "tool.truncated", turn.request_id, {"tool": name})
        return TextOut(
            f"\n[Secure Hermes: the model's '{name}' call was cut off at the output limit of "
            f"{turn.max_tokens} tokens, so it was not run. Ask for a shorter file, or for it in parts.]\n"
        )

    def _authorise_tool(self, turn: PreparedTurn, call_id: str, name: str, arguments: str) -> ToolOut | TextOut:
        scope = turn.workspace_scope
        if name in self.policy.current().workspace_tools and (bad := _outside_workspace(arguments, scope)) is not None:
            # Hermes's file tools read anywhere (../, ~/.ssh, hidden files); its own guard only
            # protects its .env. The gateway authorises every call, so it confines them here: to
            # the workspace, and for a signed-in user to that user's folder (ADR-32).
            self.audit.event("policy", "tool.path_refused", turn.request_id, {"tool": name})
            where = f"the folder '{scope}/' (paths such as '{scope}/brief.md')" if scope else "the agent's workspace"
            return TextOut(
                f"\n[Secure Hermes: '{name}' may only use files inside {where}, by a "
                f"relative path without '..' or hidden folders; '{bad}' was refused.]\n"
            )
        if scope and name.startswith("mcp_secure_docs_") and (bad := _outside_workspace(arguments, scope, _DOC_ARG)):
            # The document reader's roots are shared by every user of the runtime. For a signed-in
            # user it reads only that user's folder, by a relative path (resolved against the
            # workspace, as the file tools are); attachments reach the chat directly (ADR-32).
            self.audit.event("policy", "tool.path_refused", turn.request_id, {"tool": name})
            return TextOut(
                f"\n[Secure Hermes: '{name}' may only read files inside the folder '{scope}/' (paths such "
                f"as '{scope}/report.pdf'); '{bad}' was refused. Attach other files to the chat instead.]\n"
            )
        if name.startswith("mcp_secure_files_") and (bad := _bad_file_target(arguments, scope)) is not None:
            # make_file writes into the workspace (ADR-35): the path it writes, and the source it
            # converts, are confined like write_file's, to the user's folder for a signed-in user.
            self.audit.event("policy", "tool.path_refused", turn.request_id, {"tool": name})
            where = f"the folder '{scope}/' (paths such as '{scope}/report.pdf')" if scope else "the agent's workspace"
            return TextOut(
                f"\n[Secure Hermes: '{name}' may only write and read files inside {where}, by a "
                f"relative path without '..' or hidden folders; '{bad}' was refused.]\n"
            )
        if self.policy.allow_tool(name, turn.level):
            return ToolOut(call_id, name, arguments)
        self.audit.event("policy", "tool.denied", turn.request_id, {"tool": name, "level": turn.level.name})
        return TextOut(f"\n[Secure Hermes: the tool '{name}' is not allowed at level {turn.level.name}.]\n")

    async def _local(self, turn: PreparedTurn):
        """Answer on the local lane and stream the result; 503 when no local model may answer."""
        try:
            res = await self._local_answer(turn)
        except (LocalModelUnavailable, LocalModelInvalid) as exc:
            self.audit.checkpoint(turn.request_id, "BLOCKED", error_code="SH_LOCAL_ONLY_UNAVAILABLE")
            raise self._local_unavailable(turn, exc) from exc
        msg = res["message"]
        if msg.get("content"):
            yield TextOut(msg["content"])
        emitted_tool = False
        for call in msg.get("tool_calls") or []:
            fn = call.get("function") or {}
            arguments = fn.get("arguments") or "{}"
            if not _complete_arguments(arguments):
                yield self._truncated_call(turn, fn.get("name", ""))
                continue
            out = self._authorise_tool(turn, call.get("id", ""), fn.get("name", ""), arguments)
            emitted_tool = emitted_tool or isinstance(out, ToolOut)
            if isinstance(out, ToolOut):
                self.tracer.tool_call(turn.request_id)
            yield out
        usage = res.get("usage") or {}
        self.tracer.usage(
            turn.request_id,
            f"local:{res.get('model')}",
            int(usage.get("prompt_tokens", 0)),
            int(usage.get("completion_tokens", 0)),
        )
        self.audit.checkpoint(
            turn.request_id,
            "LOCAL_DONE",
            (time.perf_counter() - turn.started) * 1000,
            model_id=f"local:{res.get('model')}",
        )
        self.metrics.inc("sh_answers_total", lane="local")
        # Which party wrote the local answer (the device, or a provider that received plaintext):
        # the receipt's model id names the model, this names where it runs.
        provider = "device" if str(res.get("model", "")).startswith("device:") else self.local.answer_provider
        self.audit.event("gateway", "local.answered", turn.request_id, {"provider": provider, "reason": turn.reason})
        self.metrics.inc("sh_local_answers_total", provider=provider)
        finish = "tool_calls" if emitted_tool else res.get("finish_reason", "stop")
        if finish == "tool_calls" and not emitted_tool:
            finish = "stop"
        yield Done(
            finish,
            f"secure-hermes/local:{res.get('model')}",
            "local",
            int(usage.get("prompt_tokens", 0)),
            int(usage.get("completion_tokens", 0)),
        )

    async def _local_answer(self, turn: PreparedTurn) -> dict:
        """The local answer to a turn, from the most private model that may give it.

        * A Sovereign turn with an on-device model: the device, and nothing else (ADR-33).
        * A turn the policy's level routing sent local (Secret): the local-lane answer model
          (ADR-6, ADR-40).
        * Every other local turn, when the answer model sits at the cloud provider: the device
          only (ADR-41). That is a turn where a safeguard failed, was unsure or tripped, where
          either kill switch is off, or that carries the Sovereign marker without a device model.
          Plaintext must not reach the provider the safeguard, or the user, was keeping it from.

        One fallback, towards the machine only: when the answer model is down, answers badly or
        its content filter rejects the prompt, the on-device model answers if there is one. A
        device answer never falls back to a provider.
        """
        if turn.on_device:
            return await self._device_answer(turn)
        if self.local.answers_at_cloud_provider and self._safeguard_turn(turn):
            if self.device is None:
                raise LocalModelUnavailable("no on-device model for a turn that must stay off the cloud provider")
            return await self._moved_to_device(turn, "safeguard")
        try:
            return await self.local.answer(turn.original_messages, turn.tools, turn.max_tokens)
        except (LocalModelUnavailable, LocalModelInvalid) as exc:
            if self.device is None or self.local.answer_provider == "device":
                raise
            return await self._moved_to_device(turn, "filtered" if isinstance(exc, LocalModelFiltered) else "failed")

    def _safeguard_turn(self, turn: PreparedTurn) -> bool:
        """Whether the turn must stay off an answer model at the cloud provider: it is local for
        any reason but the policy's level routing, or a kill switch (the automatic one or the
        policy's ``egress_enabled``) is off. Both switches mean the same here."""
        return turn.reason not in _ROUTED_LOCAL or self._kill_switch_tripped or not self.policy.current().egress_enabled

    async def _moved_to_device(self, turn: PreparedTurn, why: str) -> dict:
        """Answer on the device a turn the local-lane answer model did not, audited and counted."""
        self.audit.event("policy", "local.moved_to_device", turn.request_id, {"level": turn.level.name, "why": why})
        self.metrics.inc("sh_local_to_device_total", why=why)
        return await self._device_answer(turn)

    def _local_unavailable(self, turn: PreparedTurn, exc: Exception) -> GatewayError:
        """The 503 for a turn no local model answered. Each message says only what is true of it."""
        if turn.on_device:
            what = "must be answered on this device, but the on-device model is unavailable. Nothing left this machine."
        elif turn.reason == "user_requested_local" and self.local.answers_at_cloud_provider:
            what = (
                "is marked Sovereign, which needs the on-device model, and none is running. "
                "It was not sent to the cloud lane or to any model for an answer."
            )
        elif self.local.answers_at_cloud_provider and self._safeguard_turn(turn):
            what = (
                "must stay off the cloud provider, and no on-device model is running to answer it. "
                "Nothing unmasked was sent to the cloud provider."
            )
        elif isinstance(exc, LocalModelFiltered):
            what = (
                "must be answered locally, but the local model's content filter rejected it and no "
                "on-device model is running. It was not sent to the cloud lane."
            )
        else:
            what = "must be answered locally, but the local model is unavailable. It was not sent to the cloud lane."
        return GatewayError(
            503,
            "SH_LOCAL_ONLY_UNAVAILABLE",
            f"This request ({turn.reason}) {what}",
            retryable=not isinstance(exc, LocalModelFiltered),
            request_id=turn.request_id,
        )

    async def _device_answer(self, turn: PreparedTurn) -> dict:
        """The on-device model's answer to the turn's original messages (marker removed)."""
        assert self.device is not None
        res = await self.device.answer(without_local_only_marker(turn.original_messages), turn.tools, turn.max_tokens)
        return {**res, "model": f"device:{res.get('model')}"}


# ---------------------------------------------------------------- helpers


async def _no_vision(deployment: str, body: dict, timeout_s: float) -> dict:
    """The image reader's model call on the device lane when the device model has no vision projector:
    the reader falls back to local OCR (ADR-33)."""
    raise RuntimeError("no vision model on the device lane")


# Reasons a turn is on the local lane because the policy's level routing sent it there: its level
# is Secret, or the Secret gate closed (a Secret turn of an approved task type whose masked text
# was still too identifying, or could not be checked, is an ordinary Secret turn again). Only these
# may be answered by an answer model at the cloud provider (ADR-40). Every other reason keeps the
# turn off that provider (ADR-41): a classifier, detector or sanitizer failure; a level raised to
# Secret only because the classifier was unsure ("low_confidence"); a guard hit, timeout or outage;
# a kill switch; an image that could not be read into text; cloud routes that all failed; and the
# Sovereign marker ("user_requested_local"), which may come from a document or a tool result and
# must therefore only ever make a turn more private.
_ROUTED_LOCAL = frozenset({"policy", "residual_risk", "residual_check_failed"})

_FINAL_CALL_NOTE = (
    "Secure Hermes: this turn has used its {n} tool calls, so no more tools can run. Do not call "
    "a tool. Answer the user now from the results above, and say briefly if anything is left "
    "undone."
)
_FINAL_CALL_FALLBACK = (
    "[Secure Hermes: this turn used its {n} tool calls before the model finished. The steps above "
    "have run; ask again to continue.]"
)


_DOC_ARG = ("path", "directory")  # the secure_docs reader's read_document / list_documents arguments


def _outside_workspace(arguments: str, scope: str | None = None, keys: tuple[str, ...] = ("path",)) -> str | None:
    """The path argument of a workspace tool call if it can leave the workspace, else None.

    With a ``scope`` (``users/<id>``, ADR-32) the path must also lie inside that folder; the
    default path (none, or ".") is then the whole shared workspace, so it is refused too.
    """
    try:
        args = json.loads(arguments or "{}")
        path = next((args.get(k) for k in keys if args.get(k) is not None), None)
    except (json.JSONDecodeError, TypeError, AttributeError):
        return None  # not a JSON object: the cut-off check handles it
    if path is None or path in ("", "."):
        return "." if scope else None
    text = str(path)
    parts = [p for p in re.split(r"[\\/]+", text) if p not in ("", ".")]
    if (
        text.startswith(("/", "~", "\\"))
        or re.match(r"^[A-Za-z]:", text)
        or ".." in parts
        or any(p.startswith(".") for p in parts)
    ):
        return text
    if scope:
        want = scope.split("/")
        if [p.casefold() for p in parts[: len(want)]] != [w.casefold() for w in want] or len(parts) < len(want):
            return text
    return None


def _bad_file_target(arguments: str, scope: str | None) -> str | None:
    """make_file's 'path' (always) and 'source' (when given) as _outside_workspace judges them."""
    if (bad := _outside_workspace(arguments, scope, ("path",))) is not None:
        return bad
    try:
        source = json.loads(arguments or "{}").get("source")
    except (json.JSONDecodeError, AttributeError):
        return None
    return _outside_workspace(arguments, scope, ("source",)) if source else None


def _complete_arguments(arguments: str) -> bool:
    """Tool arguments must be one complete JSON object; output cut off at the token limit is not."""
    try:
        return isinstance(json.loads(arguments or "{}"), dict)
    except (json.JSONDecodeError, TypeError):
        return False


def _string_leaves(arguments: str) -> list[str]:
    """The string values of a tool call's JSON arguments (unescaped), or the raw text."""
    try:
        parsed = json.loads(arguments)
    except (json.JSONDecodeError, TypeError):
        return [str(arguments)]
    out, stack = [], [parsed]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            out.append(node)
        elif isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            stack.extend(node.values())
    return out


def _validate_tools(tools, request_id: str) -> list[dict] | None:
    if tools is None:
        return None
    if not isinstance(tools, list) or not all(
        isinstance(t, dict)
        and t.get("type", "function") == "function"
        and isinstance(t.get("function"), dict)
        and isinstance(t["function"].get("name"), str)
        and t["function"]["name"]
        for t in tools
    ):
        raise GatewayError(
            400,
            "SH_BAD_TOOLS",
            "tools must be a list of function tools",
            type_="invalid_request_error",
            request_id=request_id,
        )
    return tools


def _max_tokens(body: dict, cap: int) -> int:
    requested = body.get("max_completion_tokens") or body.get("max_tokens") or cap
    try:
        return max(1, min(int(requested), cap))
    except (TypeError, ValueError, OverflowError):  # a list, "abc", 1e400
        return cap


def _tool_iterations(messages: list) -> int:
    """Assistant tool-call rounds since the last user message."""
    n = 0
    for m in reversed(messages):
        if not isinstance(m, dict):
            continue
        if m.get("role") == "user":
            break
        if m.get("role") == "assistant" and m.get("tool_calls"):
            n += 1
    return n


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


_IDENTIFYING = frozenset({"PERSON", "ORG", "LOC", "CODENAME", "ID", "IBAN", "TRN", "CONTACT"})


def _system_only_tokens(outbound: list[dict], messages: list[dict], vault: SessionVault) -> frozenset[str]:
    """Identifying tokens in the masked system prompt whose value is in no message the user wrote.

    A signed-in user is shown these as [withheld] (ADR-32). The scenario test found that Bob,
    typing "[PERSON_1]", was answered with the server account's name, which only Hermes's system
    prompt holds ("User home directory: /Users/<name>"). Tool results do not count as the user's:
    they carry the same home-directory paths. Dates and amounts are not identifying.
    """
    system = "\n".join(_text_of(m.get("content")) for m in outbound if m.get("role") == "system")
    tokens = {m.group(0) for m in TOKEN_RE.finditer(system) if m.group(1) in _IDENTIFYING}
    if not tokens:
        return frozenset()
    typed = norm("\n".join(_text_of(m.get("content")) for m in messages if m.get("role") == "user"))
    return frozenset(t for t in tokens if (value := vault.reveal(t)) and norm(value) not in typed)


class _CloudStream:
    """One streamed cloud answer: restores text, reasoning and tool arguments as they arrive, and
    records what the model authored (masked) so the next turn can send it back unchanged (ADR-23).
    Each handler takes one provider event and yields what goes to the client."""

    def __init__(self, gateway: Gateway, turn: PreparedTurn):
        self.gw, self.turn = gateway, turn
        # What the user is shown is restored through the user's view of the vault (ADR-32); tool
        # arguments are restored from the whole vault, so paths in the system prompt still work.
        self.restorer = StreamRestorer(turn.vault.user_view())
        self.thinker = StreamRestorer(turn.vault.user_view())  # reasoning refers to [TYPE_n] tokens too
        self.route = gateway.egress.models[0]
        self.model_name, self.attempts, self.started = "", 0, False
        self.authored_text: list[str] = []  # what the model wrote, masked: streamed text...
        self.authored_args: list[str] = []  # ...and its tool arguments' string values
        self.restored_text: list[str] = []  # the answer text as restored, paired with authored_text
        self.emitted_tool = False
        self.said = False
        self.egress_started, self.first_event = time.perf_counter(), False

    def _first(self) -> None:
        """The first streamed event: the cloud model's time to first token (§K alert table)."""
        if not self.first_event:
            self.first_event = True
            self.gw.metrics.observe("sh_cloud_ttft_seconds", time.perf_counter() - self.egress_started)

    def route_selected(self, ev: RouteSelected):
        """A cloud route began to answer: note its model and attempt count, and checkpoint STREAMING."""
        self.model_name, self.attempts, self.started, self.route = ev.model.name, ev.attempts, True, ev.model
        self.turn.cloud_model = ev.model.name
        self.gw.audit.checkpoint(self.turn.request_id, "STREAMING", model_id=ev.model.name)
        return ()

    def reasoning(self, ev: ReasoningDelta):
        """A piece of the model's reasoning: restored, kept for the thinking view and passed on."""
        self._first()
        out = self.thinker.feed(ev.text)
        if out:
            self.gw._think(self.turn, out)
            yield ReasonOut(out)

    def text(self, ev: TextDelta):
        """A piece of the answer: recorded as the model wrote it (masked) and passed on restored."""
        self._first()
        yield from self._flush_thinking()
        self.authored_text.append(ev.text)
        self.said = self.said or bool(ev.text.strip())
        out = self.restorer.feed(ev.text)
        if out:
            self.restored_text.append(out)
            yield TextOut(out)

    def tool_call(self, ev: ToolCall):
        """A tool call, its arguments restored: passed on if the gateway authorises it, a notice in
        its place if it is refused or its arguments were cut short, nothing on a turn's final call."""
        self._first()
        yield from self._flush_thinking()
        yield from self._flush_text()
        turn = self.turn
        if not _complete_arguments(ev.arguments):
            notice = self.gw._truncated_call(turn, ev.name)
            self.restored_text.append(notice.text)
            self.said = True
            yield notice
            return
        if turn.final:  # the provider ignored tool_choice=none: drop the call
            self.gw.audit.event("policy", "tool.dropped_at_limit", turn.request_id, {"tool": ev.name})
            return
        self.authored_args.extend(_string_leaves(ev.arguments))
        pairs: list[tuple[str, str]] = []
        restored = restore_tool_arguments(ev.arguments, turn.vault, self.restorer.stats, pairs)
        for r, m in pairs:  # so the call comes back to the model exactly as it wrote it
            turn.vault.note_echo(r, m)
        self.emitted_tool = True
        out = self.gw._authorise_tool(turn, ev.id, ev.name, restored)
        if isinstance(out, ToolOut):
            self.gw.tracer.tool_call(turn.request_id)
        yield out

    def finished(self, ev: Finished):
        """The end of the answer: what was still held back, then ``Done`` with the finish reason and
        token counts. Notes in the vault what the model authored, and records the finished call."""
        yield from self._flush_text()
        turn = self.turn
        turn.vault.note_authored("\n".join(["".join(self.authored_text), *self.authored_args]))
        turn.vault.note_echo("".join(self.restored_text), "".join(self.authored_text))
        finish = ev.finish_reason
        if finish == "tool_calls" and not self.emitted_tool:
            finish = "stop"  # every call was dropped or refused: Hermes must not wait for tools
        if turn.final:
            finish = "stop"
            if not self.said:
                yield TextOut(_FINAL_CALL_FALLBACK.format(n=self.gw.policy.current().max_tool_iterations))
        tail = self.thinker.flush()
        if tail:
            yield ReasonOut(tail)
        self.gw._think(turn, tail, done=True)
        self._audit_done(ev)
        yield Done(finish, f"secure-hermes/cloud:{self.model_name}", "cloud", ev.input_tokens, ev.output_tokens)

    def _flush_thinking(self):
        """Reasoning the restorer was still holding back, before text or a tool call follows it."""
        tail = self.thinker.flush()
        if tail:
            self.gw._think(self.turn, tail)
            yield ReasonOut(tail)

    def _flush_text(self):
        """Answer text the restorer was still holding back, before a tool call or the end follows it."""
        tail = self.restorer.flush()
        if tail:
            self.restored_text.append(tail)
            yield TextOut(tail)

    def _audit_done(self, ev: Finished) -> None:
        """Record the finished cloud call: egress receipt with tokens and cost, metrics, the DONE
        checkpoint and the restore statistics."""
        turn, audit, stats = self.turn, self.gw.audit, self.restorer.stats
        cost = self.route.cost_usd(ev.input_tokens, ev.output_tokens)
        audit.egress(
            turn.request_id,
            {"messages": turn.outbound, "tools": turn.tools},
            provider="azure-foundry",
            model=self.model_name,
            input_tokens=ev.input_tokens,
            output_tokens=ev.output_tokens,
            cost_usd=cost,
            guard_result="pass",
            attempts=self.attempts,
            cached_input_tokens=ev.cached_input_tokens,
        )
        self.gw.metrics.cloud_call(ev.input_tokens, ev.output_tokens, cost, ev.cached_input_tokens)
        self.gw.tracer.usage(turn.request_id, self.model_name, ev.input_tokens, ev.output_tokens)
        self.gw.metrics.inc("sh_answers_total", lane="cloud")
        if stats.withheld:
            self.gw.metrics.inc("sh_answers_withheld_total")
        audit.checkpoint(turn.request_id, "DONE", (time.perf_counter() - turn.started) * 1000)
        audit.event(
            "restore",
            "restore.stats",
            turn.request_id,
            {"exact": stats.exact, "repaired": stats.repaired, "withheld": stats.withheld, "calcs": stats.calcs},
        )


_ATTACHMENT_PARTS = {"image_url", "input_image", "image", "file", "input_file"}
_NON_TEXT_KEYS = {"role", "type", "id", "tool_call_id", "name"}


def _text_tokens(messages: object) -> int:
    """Estimated tokens of the text in ``messages``, image and file parts excluded. Iterative, so
    a deeply nested body cannot exhaust the stack."""
    total, stack = 0, [messages]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            total += estimate_tokens(node)
        elif isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict) and node.get("type") not in _ATTACHMENT_PARTS:
            stack.extend(v for k, v in node.items() if k not in _NON_TEXT_KEYS)
    return total


def _has_attachments(messages) -> bool:
    return any(
        isinstance(m, dict)
        and isinstance(m.get("content"), list)
        and any(isinstance(p, dict) and p.get("type") in _ATTACHMENT_PARTS for p in m["content"])
        for m in messages or []
    )


def _decode_attachment(part: dict, index: int) -> tuple[str, bytes]:
    """(file name, bytes) from an OpenAI-style image or file part. Remote URLs are never fetched."""
    ptype = part["type"]
    if ptype in ("file", "input_file"):
        spec = part.get("file", part) if ptype == "file" else part
        if not isinstance(spec, dict):
            raise AttachmentError(400, "SH_BAD_ATTACHMENT", f"attachment-{index}: 'file' must be an object")
        url = spec.get("file_data") or ""
        name = spec.get("filename") or f"attachment-{index}"
        name = name if isinstance(name, str) else f"attachment-{index}"
        if not url and spec.get("file_id"):
            raise AttachmentError(
                422,
                "SH_REMOTE_ATTACHMENT",
                f"{name}: uploaded-file ids are not supported; send the file content itself.",
            )
    else:
        ref = part.get("image_url", part.get("image"))
        url = ref.get("url", "") if isinstance(ref, dict) else (ref or "")
        name = f"image-{index}"
    if not isinstance(url, str):
        raise AttachmentError(400, "SH_BAD_ATTACHMENT", f"{name}: the attachment's data must be a string")
    if not url.startswith("data:"):
        if url.startswith(("http://", "https://")):
            raise AttachmentError(
                422, "SH_REMOTE_ATTACHMENT", "links to remote images or files are not fetched; attach the file itself."
            )
        try:
            return name, base64.b64decode(url, validate=True)  # bare base64 (Responses API style)
        except (binascii.Error, ValueError) as exc:
            raise AttachmentError(400, "SH_BAD_ATTACHMENT", f"{name}: the attachment is not valid base64") from exc
    header, _, payload = url.partition(",")
    if ";base64" not in header:
        raise AttachmentError(400, "SH_BAD_ATTACHMENT", f"{name}: only base64 data URLs are supported")
    try:
        return name, base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AttachmentError(400, "SH_BAD_ATTACHMENT", f"{name}: the attachment is not valid base64") from exc
