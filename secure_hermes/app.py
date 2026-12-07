"""HTTP layer: the OpenAI-compatible endpoint Hermes is pinned to (interface I4).

POST /v1/chat/completions        streamed (SSE) or not; Bearer key; session from X-SH-Session,
                                 ?sh_session= or /s/<id>/v1 (ADR-13, ADR-24)
GET  /v1/models                  the single model id Hermes sees
POST /v1/documents               read uploaded files into labelled text, locally (sh-docs, I2)
GET  /admin/sessions/<id>/requests   content-free receipts of the caller's own session
GET  /admin/sessions/<id>/thinking   the model's reasoning for the caller's own session, restored
POST /admin/kill-switch/reset    re-enable egress after a tripped kill switch (operator key only)
GET  /healthz, /readyz           liveness; readiness of NER, local model and policy, and whether the
                                 on-device model answers when one is configured (content-free)

Sessions are scoped by the client key and split per conversation (secure_hermes.sessions, ADR-26).
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.datastructures import UploadFile

from . import __version__
from .attachments.convert import Transcriber
from .attachments.service import DocumentService, render
from .attachments.types import AttachmentError
from .attachments.vision import ImageReader
from .audit import AuditStore
from .config import Settings, load_settings
from .device_model import DeviceModel
from .egress import CloudEgress
from .gateway import Done, Gateway, GatewayError, PreparedTurn, ReasonOut, StreamFailed, TextOut, ToolOut
from .guard import EgressGuard
from .local_model import LocalModel
from .offline import OfflineCloud, OfflineLocal
from .policy import Policy
from .retention import UPLOADS_TTL_S, WORKSPACE_TTL_S, purge_older_than
from .sanitizer.dictionary import Allowlist, Dictionary
from .sanitizer.ner import DisabledNer, GlinerDetector
from .sanitizer.pipeline import Sanitizer
from .sessions import (
    conversation_session,
    owner_of,
    scoped,
    take_conversation_marker,
    take_user_marker,
    unscoped,
    user_folder,
)
from .vault import VaultStore

log = logging.getLogger("secure_hermes")
_SESSION_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
MODEL_ID = "secure-hermes"


def build_gateway(settings: Settings) -> Gateway:
    """Wire the components (composition root)."""
    policy = Policy(settings.policy_path)
    dictionary = Dictionary(settings.dictionary_dir)
    allowlist = Allowlist(settings.allowlist_path)
    ner = GlinerDetector(settings.ner_model, settings.ner_threshold) if settings.ner_enabled else DisabledNer()
    if settings.offline:  # simulated model services (secure_hermes.offline); never for evaluations
        local, egress = OfflineLocal(), OfflineCloud()
    else:
        local = LocalModel(
            settings.local, settings.local_detect_deployment, settings.local_answer_deployment, settings.local_timeout_s
        )
        egress = CloudEgress(
            settings.cloud,
            settings.cloud_models,
            connect_s=settings.egress_connect_s,
            first_token_s=settings.egress_first_token_s,
            total_s=settings.egress_total_s,
        )
    documents = DocumentService(
        policy, ImageReader(local.complete, settings.local_vision_deployment), Transcriber(settings.transcription_model)
    )
    return Gateway(
        settings,
        policy,
        Sanitizer(policy, dictionary, allowlist, ner, local),
        EgressGuard(policy, dictionary, allowlist, ner, settings.guard_ner_threshold),
        egress,
        local,
        VaultStore(settings.vault_ttl_s),
        AuditStore(settings.db_path),
        documents,
        _device_model(settings),
    )


def _device_model(settings: Settings) -> DeviceModel | None:
    """The on-device model for Sovereign turns (ADR-33), when ``SH_DEVICE_MODEL_URL`` is set. It is
    a real server on this machine, so it is used in offline mode too."""
    if not settings.device_model_url:
        return None
    host = urlsplit(settings.device_model_url).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("SH_DEVICE_MODEL_URL points at %s, not this machine: Sovereign turns will go there", host)
    return DeviceModel(settings.device_model_url, settings.device_model_name, settings.device_timeout_s)


def create_app(gateway: Gateway | None = None, settings: Settings | None = None) -> FastAPI:
    """The gateway's HTTP app. The gateway is built in the lifespan (or injected, for tests)."""
    access = _Access()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        gw = gateway or build_gateway(settings or load_settings())
        access.gateway = gw
        await asyncio.to_thread(gw.sanitizer.ner.load)  # load GLiNER before taking traffic
        purge = asyncio.create_task(_purge_loop(gw))
        if gw.settings.offline:
            log.warning("OFFLINE MODE (SH_OFFLINE=1): Core42 and Azure Foundry are simulated; answers are not real")
        if gw.device is not None:
            log.info("Sovereign turns are answered on this device: %s at %s", gw.device.model_name, gw.device.base_url)
        log.info(
            "Secure Hermes gateway ready (release %s, policy %s)", gw.settings.release_id, gw.policy.current().version
        )
        try:
            yield
        finally:
            purge.cancel()
            await gw.egress.aclose()
            await gw.local.aclose()
            if gw.device is not None:
                await gw.device.aclose()
            if gw.documents is not None:
                await gw.documents.reader.aclose()
            gw.audit.close()

    app = FastAPI(title="Secure Hermes gateway", version=__version__, lifespan=lifespan)

    @app.exception_handler(GatewayError)
    async def _gateway_error(_: Request, exc: GatewayError):
        return JSONResponse(exc.body(), status_code=exc.status)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        # A bug, not a policy decision: the client gets the same typed JSON error shape as every
        # other failure, and the traceback goes to the log (no request content is logged).
        log.exception("unhandled %s on %s %s", type(exc).__name__, request.method, request.url.path)
        return JSONResponse(
            GatewayError(500, "SH_INTERNAL", "internal gateway error", type_="server_error").body(), status_code=500
        )

    _health_routes(app, access)
    _session_routes(app, access)
    _document_routes(app, access)
    _operator_routes(app, access)
    _chat_routes(app, access)
    return app


class _Access:
    """The running gateway and who is calling: runtime keys (owners of sessions) and operator keys."""

    gateway: Gateway | None = None

    def gw(self) -> Gateway:
        if self.gateway is None:
            raise RuntimeError("the gateway is built in the app lifespan; use the app inside it")
        return self.gateway

    @staticmethod
    def bearer(request: Request) -> str:
        header = request.headers.get("authorization", "")
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def client_owner(self, request: Request) -> str:
        """The caller's owner id if it holds a gateway (runtime) key; else a 401."""
        key = self.bearer(request)
        if not (key and any(hmac.compare_digest(key, k) for k in self.gw().settings.gateway_keys)):
            raise GatewayError(401, "SH_UNAUTHORIZED", "invalid gateway key", type_="authentication_error")
        return owner_of(key)

    def require_operator(self, request: Request) -> None:
        """A runtime key is refused: the agent holding it runs tools (ADR-26)."""
        key, admin = self.bearer(request), self.gw().settings.admin_keys
        if not admin:
            raise GatewayError(
                403,
                "SH_ADMIN_DISABLED",
                "set SH_ADMIN_KEYS to allow a kill-switch reset over HTTP; restarting the gateway also resets it",
                type_="permission_error",
            )
        if not (key and any(hmac.compare_digest(key, k) for k in admin)):
            raise GatewayError(
                403, "SH_FORBIDDEN", "an operator key (SH_ADMIN_KEYS) is required", type_="permission_error"
            )


def _session_param(session_id: str) -> str:
    if not _SESSION_RE.match(session_id):
        raise GatewayError(400, "SH_SESSION_REQUIRED", "invalid session id", type_="invalid_request_error")
    return session_id


def _health_routes(app: FastAPI, access: _Access) -> None:
    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz():
        g = access.gw()
        checks = {
            "ner": bool(getattr(g.sanitizer.ner, "ready", False)),
            "policy": True,
            "local_model": await g.local.health(),
            "kill_switch_tripped": g.kill_switch_tripped,
        }
        if g.device is not None:
            # Informational: when it is down only Sovereign turns are refused (503), so the gateway
            # stays ready for everything else.
            checks["device_model"] = await g.device.health()
        mode = "offline-simulated" if g.settings.offline else "live"
        try:
            g.policy.current()
        except Exception:  # noqa: BLE001 - any policy load error means not ready
            checks["policy"] = False
        ready = checks["ner"] and checks["policy"] and checks["local_model"]
        return JSONResponse({"ready": ready, "mode": mode, "checks": checks}, status_code=200 if ready else 503)

    @app.get("/v1/models")
    @app.get("/s/{path_session}/v1/models")
    async def models(request: Request, path_session: str = ""):
        access.client_owner(request)
        return {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "secure-hermes"}]}


def _session_routes(app: FastAPI, access: _Access) -> None:
    @app.get("/admin/sessions/{session_id}/requests")
    async def session_requests(session_id: str, request: Request, since: float = 0.0):
        """Privacy receipt for a session: levels, decisions, span counts, cost, and the masked
        text that left (never originals). For the portal; only the caller's own sessions."""
        owner = access.client_owner(request)
        records = access.gw().session_receipts(scoped(owner, _session_param(session_id)), since)
        for r in records:
            r["session_id"] = unscoped(owner, r["session_id"]) if r.get("session_id") else r.get("session_id")
        return {"session_id": session_id, "requests": records}

    @app.get("/admin/sessions/{session_id}/thinking")
    async def session_thinking(session_id: str, request: Request, since: float = 0.0):
        """The cloud model's reasoning summaries for a session, restored locally (ADR-21). Real
        values, so kept apart from the content-free receipts; for the portal; only the caller's own
        sessions."""
        owner = access.client_owner(request)
        return {
            "session_id": session_id,
            "thinking": access.gw().session_thinking(scoped(owner, _session_param(session_id)), since),
        }


def _document_routes(app: FastAPI, access: _Access) -> None:
    @app.post("/v1/documents")
    async def documents(request: Request):
        """sh-docs (interface I2): read uploaded files into labelled text, locally. Nothing is
        stored and nothing goes to the cloud model; the caller puts the returned text into the
        conversation, where it is masked like any other text."""
        access.client_owner(request)
        service = access.gw().documents
        if service is None:
            raise GatewayError(503, "SH_DOCS_DISABLED", "the document service is not configured")
        form = await request.form()
        files = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
        if not files:
            raise GatewayError(
                400, "SH_NO_FILES", "send one or more files in the 'files' field", type_="invalid_request_error"
            )
        limit, max_files = service.limits().max_bytes, service.limits().max_files
        results = []
        for f in files[:max_files]:
            data = await f.read(limit + 1)
            try:
                if len(data) > limit:
                    raise AttachmentError(
                        413, "SH_DOC_TOO_LARGE", f"{f.filename}: over the {limit // 1_000_000} MB limit"
                    )
                att = await service.ingest_cached(f.filename or "upload", data)
                results.append({**att.summary(), "text": render(att)})
            except AttachmentError as exc:
                results.append({"name": f.filename, "error": {"code": exc.code, "message": exc.message}})
        too_many = {"code": "SH_DOC_TOO_MANY", "message": f"only {max_files} files per request; send the rest again"}
        results += [{"name": f.filename, "error": too_many} for f in files[max_files:]]
        return {"documents": results}


def _operator_routes(app: FastAPI, access: _Access) -> None:
    @app.post("/admin/kill-switch/reset")
    async def reset_kill_switch(request: Request):
        """Operator only: a runtime key is refused, because the agent holding it runs tools and
        could otherwise switch egress back on after a leak tripped the switch (ADR-26)."""
        access.require_operator(request)
        access.gw().reset_kill_switch()
        return {"kill_switch_tripped": False}


def _client_session(request: Request, path_session: str) -> tuple[str, bool]:
    """The session id the client named, and whether it came in the X-SH-Session header.

    The architecture pins the session with Hermes' session_affinity_header (v0.22.5). The installed
    Hermes v0.14 has no such option but keeps a query string on base_url for its main calls, so
    ?sh_session=<id> is accepted (ADR-13). Its auxiliary client (vision, compression) drops the
    query string, so the session may also be the first path segment: /s/<id>/v1/... (ADR-24).
    """
    header_session = request.headers.get("x-sh-session")
    session_id = header_session or path_session or request.query_params.get("sh_session", "")
    if not _SESSION_RE.match(session_id) or len(session_id) > 100:
        raise GatewayError(
            400,
            "SH_SESSION_REQUIRED",
            "a session id is required: X-SH-Session header or ?sh_session= on the base URL",
            type_="invalid_request_error",
        )
    return session_id, bool(header_session)


async def _json_body(request: Request) -> dict:
    """The request body as a JSON object; anything else is a 400 (adversarial test, 2026-11-12:
    deep nesting raised RecursionError and a lone surrogate failed later on encoding, both 500s)."""
    raw = await request.body()
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError) as exc:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        raise GatewayError(400, "SH_BAD_JSON", "request body is not JSON", type_="invalid_request_error") from exc
    if not isinstance(body, dict):
        raise GatewayError(400, "SH_BAD_JSON", "request body must be a JSON object", type_="invalid_request_error")
    if b"\\ud" in raw.lower():  # a \uD800-\uDFFF escape: valid only as half of a surrogate pair
        try:
            json.dumps(body, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError as exc:
            raise GatewayError(
                400, "SH_BAD_JSON", "request body has a lone surrogate (invalid Unicode)", type_="invalid_request_error"
            ) from exc
    return body


def _chat_routes(app: FastAPI, access: _Access) -> None:
    @app.post("/v1/chat/completions")
    @app.post("/s/{path_session}/v1/chat/completions")
    async def chat_completions(request: Request, path_session: str = ""):
        owner = access.client_owner(request)
        session_id, from_header = _client_session(request, path_session)
        body = await _json_body(request)
        conversation = take_conversation_marker(body.get("messages"))  # removed before anything reads them
        user = take_user_marker(body.get("messages"))  # a signed-in user's folder (ADR-32)
        if not from_header:
            session_id = conversation_session(session_id, body.get("messages"), conversation)
        gw = access.gw()
        turn = await gw.prepare(
            body,
            scoped(owner, session_id),
            request.headers.get("x-sh-turn"),
            workspace_scope=user_folder(user) if user else None,
        )
        events = gw.execute(turn)
        first = await events.__anext__()  # errors before the first event become HTTP errors
        headers = {"x-sh-request-id": turn.request_id, "x-sh-lane": turn.lane, "x-sh-level": turn.level.name}
        if body.get("stream"):
            include_usage = bool((body.get("stream_options") or {}).get("include_usage"))
            return StreamingResponse(
                _sse(turn, first, events, include_usage), media_type="text/event-stream", headers=headers
            )
        return JSONResponse(await _collect(turn, first, events), headers=headers)


# ---------------------------------------------------------------- response rendering


def _chunk(turn: PreparedTurn, model: str, delta: dict, finish: str | None = None) -> str:
    payload = {
        "id": f"chatcmpl-{turn.request_id}",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _sse(turn: PreparedTurn, first, events, include_usage: bool):
    model = MODEL_ID
    yield _chunk(turn, model, {"role": "assistant", "content": ""})
    tool_index = 0

    async def all_events():
        yield first
        async for ev in events:
            yield ev

    try:
        async for ev in all_events():
            if isinstance(ev, TextOut):
                yield _chunk(turn, model, {"content": ev.text})
            elif isinstance(ev, ReasonOut):  # Hermes reads reasoning_content as the model's thinking
                yield _chunk(turn, model, {"reasoning_content": ev.text})
            elif isinstance(ev, ToolOut):
                yield _chunk(
                    turn,
                    model,
                    {
                        "tool_calls": [
                            {
                                "index": tool_index,
                                "id": ev.id,
                                "type": "function",
                                "function": {"name": ev.name, "arguments": ev.arguments},
                            }
                        ]
                    },
                )
                tool_index += 1
            elif isinstance(ev, StreamFailed):
                err = {
                    "error": {
                        "type": "provider_error",
                        "code": ev.code,
                        "message": ev.message,
                        "request_id": turn.request_id,
                    }
                }
                yield f"data: {json.dumps(err)}\n\n"
                break
            elif isinstance(ev, Done):
                model = ev.model
                yield _chunk(turn, model, {}, ev.finish_reason)
                if include_usage:
                    usage = {
                        "prompt_tokens": ev.input_tokens,
                        "completion_tokens": ev.output_tokens,
                        "total_tokens": ev.input_tokens + ev.output_tokens,
                    }
                    chunk = {
                        "id": f"chatcmpl-{turn.request_id}",
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [],
                        "usage": usage,
                    }
                    yield "data: " + json.dumps(chunk) + "\n\n"
    except GatewayError as exc:  # e.g. local model failed after a provider fallback
        yield f"data: {json.dumps(exc.body())}\n\n"
    yield "data: [DONE]\n\n"


async def _collect(turn: PreparedTurn, first, events) -> dict:
    text, calls, done, thinking = [], [], None, []

    async def all_events():
        yield first
        async for ev in events:
            yield ev

    async for ev in all_events():
        if isinstance(ev, TextOut):
            text.append(ev.text)
        elif isinstance(ev, ReasonOut):
            thinking.append(ev.text)
        elif isinstance(ev, ToolOut):
            calls.append({"id": ev.id, "type": "function", "function": {"name": ev.name, "arguments": ev.arguments}})
        elif isinstance(ev, StreamFailed):
            raise GatewayError(
                502, ev.code, ev.message, type_="provider_error", retryable=True, request_id=turn.request_id
            )
        elif isinstance(ev, Done):
            done = ev
    message: dict = {"role": "assistant", "content": "".join(text) or None}
    if calls:
        message["tool_calls"] = calls
    if thinking:
        message["reasoning_content"] = "".join(thinking)
    return {
        "id": f"chatcmpl-{turn.request_id}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": done.model if done else MODEL_ID,
        "choices": [{"index": 0, "message": message, "finish_reason": done.finish_reason if done else "stop"}],
        "usage": {
            "prompt_tokens": done.input_tokens if done else 0,
            "completion_tokens": done.output_tokens if done else 0,
            "total_tokens": (done.input_tokens + done.output_tokens) if done else 0,
        },
    }


def purge_once(gw: Gateway) -> dict[str, int]:
    """One round of the retention jobs (NFR7): vaults and uploads after 24 h, request metadata
    after 30 days, Hermes's workspace files after 30 days without change."""
    counts = {
        "vaults": gw.vaults.purge_expired(),
        "requests": gw.audit.purge(),
        "uploads": purge_older_than(gw.settings.uploads_dir, UPLOADS_TTL_S),
        "workspace": purge_older_than(gw.settings.workspace_dir, WORKSPACE_TTL_S),
    }
    gw.prune_sent()
    if any(counts.values()):
        log.info("retention purge: %s", counts)
        gw.audit.event("gateway", "retention.purge", None, counts)
    return counts


async def _purge_loop(gw: Gateway, every_s: float = 600.0) -> None:
    while True:
        await asyncio.sleep(every_s)
        await asyncio.to_thread(purge_once, gw)


def main() -> None:  # pragma: no cover - CLI entry point
    """Run the gateway with uvicorn on SH_HOST:SH_PORT (127.0.0.1:8787 by default)."""
    import os

    import uvicorn

    logging.basicConfig(
        level=os.environ.get("SH_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    uvicorn.run(create_app(), host=os.environ.get("SH_HOST", "127.0.0.1"), port=int(os.environ.get("SH_PORT", "8787")))


if __name__ == "__main__":  # pragma: no cover
    main()
