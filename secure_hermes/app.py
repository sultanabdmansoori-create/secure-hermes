"""HTTP layer: the OpenAI-compatible endpoint Hermes is pinned to (interface I4).

POST /v1/chat/completions   streamed (SSE) or not; Bearer key; X-SH-Session header
GET  /v1/models             the single model id Hermes sees
GET  /healthz, /readyz      liveness; readiness of NER, local model and policy (content-free)
POST /admin/kill-switch/reset   re-enable egress after a tripped kill switch
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.datastructures import UploadFile

from .attachments.convert import Transcriber
from .attachments.service import DocumentService, render
from .attachments.types import AttachmentError
from .attachments.vision import ImageReader
from .audit import AuditStore
from .config import Settings, load_settings
from .egress import CloudEgress
from .gateway import Done, Gateway, GatewayError, PreparedTurn, ReasonOut, StreamFailed, TextOut, ToolOut
from .guard import EgressGuard
from .local_model import LocalModel
from .policy import Policy
from .sanitizer.dictionary import Allowlist, Dictionary
from .sanitizer.ner import DisabledNer, GlinerDetector
from .sanitizer.pipeline import Sanitizer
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
    local = LocalModel(settings.local, settings.local_detect_deployment, settings.local_answer_deployment,
                       settings.local_timeout_s)
    egress = CloudEgress(settings.cloud, settings.cloud_models, connect_s=settings.egress_connect_s,
                         first_token_s=settings.egress_first_token_s, total_s=settings.egress_total_s)
    documents = DocumentService(policy, ImageReader(settings.local, settings.local_vision_deployment),
                                Transcriber(settings.transcription_model))
    return Gateway(settings, policy, Sanitizer(policy, dictionary, allowlist, ner, local),
                   EgressGuard(policy, dictionary, allowlist, ner, settings.guard_ner_threshold), egress, local,
                   VaultStore(settings.vault_ttl_s), AuditStore(settings.db_path), documents)


def create_app(gateway: Gateway | None = None, settings: Settings | None = None) -> FastAPI:
    state: dict = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        gw = gateway or build_gateway(settings or load_settings())
        state["gw"] = gw
        await asyncio.to_thread(gw.sanitizer.ner.load)  # load GLiNER before taking traffic
        purge = asyncio.create_task(_purge_loop(gw))
        log.info("Secure Hermes gateway ready (release %s, policy %s)", gw.settings.release_id,
                 gw.policy.current().version)
        try:
            yield
        finally:
            purge.cancel()
            await gw.egress.aclose()
            await gw.local.aclose()
            if gw.documents is not None:
                await gw.documents.reader.aclose()
            gw.audit.close()

    app = FastAPI(title="Secure Hermes gateway", version="0.1.0", lifespan=lifespan)

    def gw() -> Gateway:
        return state["gw"]

    def authorised(request: Request) -> bool:
        header = request.headers.get("authorization", "")
        key = header[7:].strip() if header.lower().startswith("bearer ") else ""
        return bool(key) and any(hmac.compare_digest(key, k) for k in gw().settings.gateway_keys)

    @app.exception_handler(GatewayError)
    async def _gateway_error(_: Request, exc: GatewayError):
        return JSONResponse(exc.body(), status_code=exc.status)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz():
        g = gw()
        checks = {"ner": bool(getattr(g.sanitizer.ner, "ready", False)), "policy": True,
                  "local_model": await g.local.health(), "kill_switch_tripped": g._kill_switch_tripped}
        try:
            g.policy.current()
        except Exception:  # noqa: BLE001 - any policy load error means not ready
            checks["policy"] = False
        ready = checks["ner"] and checks["policy"] and checks["local_model"]
        return JSONResponse({"ready": ready, "checks": checks}, status_code=200 if ready else 503)

    @app.get("/v1/models")
    async def models(request: Request):
        if not authorised(request):
            raise GatewayError(401, "SH_UNAUTHORIZED", "invalid gateway key", type_="authentication_error")
        return {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "secure-hermes"}]}

    @app.get("/admin/sessions/{session_id}/requests")
    async def session_requests(session_id: str, request: Request, since: float = 0.0):
        """Privacy receipt for a session: levels, decisions, span counts, cost, and the masked
        text that left (never originals). For the portal; requires a gateway key."""
        if not authorised(request):
            raise GatewayError(401, "SH_UNAUTHORIZED", "invalid gateway key", type_="authentication_error")
        if not _SESSION_RE.match(session_id):
            raise GatewayError(400, "SH_SESSION_REQUIRED", "invalid session id", type_="invalid_request_error")
        return {"session_id": session_id, "requests": gw().session_receipts(session_id, since)}

    @app.get("/admin/sessions/{session_id}/thinking")
    async def session_thinking(session_id: str, request: Request, since: float = 0.0):
        """The cloud model's reasoning summaries for a session, restored locally (ADR-21). Real
        values, so kept apart from the content-free receipts; for the portal; requires a gateway key."""
        if not authorised(request):
            raise GatewayError(401, "SH_UNAUTHORIZED", "invalid gateway key", type_="authentication_error")
        if not _SESSION_RE.match(session_id):
            raise GatewayError(400, "SH_SESSION_REQUIRED", "invalid session id", type_="invalid_request_error")
        return {"session_id": session_id, "thinking": gw().session_thinking(session_id, since)}

    @app.post("/v1/documents")
    async def documents(request: Request):
        """sh-docs (interface I2): read uploaded files into labelled text, locally. Nothing is stored
        and nothing leaves; the caller puts the returned text into the conversation, where it is
        masked like any other text."""
        if not authorised(request):
            raise GatewayError(401, "SH_UNAUTHORIZED", "invalid gateway key", type_="authentication_error")
        if gw().documents is None:
            raise GatewayError(503, "SH_DOCS_DISABLED", "the document service is not configured")
        form = await request.form()
        files = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
        if not files:
            raise GatewayError(400, "SH_NO_FILES", "send one or more files in the 'files' field",
                               type_="invalid_request_error")
        limit = gw().documents.limits().max_bytes
        results = []
        for f in files[:10]:
            data = await f.read(limit + 1)
            try:
                if len(data) > limit:
                    raise AttachmentError(413, "SH_DOC_TOO_LARGE", f"{f.filename}: over the {limit // 1_000_000} MB limit")
                att = await gw().documents.ingest_cached(f.filename or "upload", data)
                results.append({**att.summary(), "text": render(att)})
            except AttachmentError as exc:
                results.append({"name": f.filename, "error": {"code": exc.code, "message": exc.message}})
        return {"documents": results}

    @app.post("/admin/kill-switch/reset")
    async def reset_kill_switch(request: Request):
        if not authorised(request):
            raise GatewayError(401, "SH_UNAUTHORIZED", "invalid gateway key", type_="authentication_error")
        gw().reset_kill_switch()
        return {"kill_switch_tripped": False}

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        if not authorised(request):
            raise GatewayError(401, "SH_UNAUTHORIZED", "invalid gateway key", type_="authentication_error")
        # The architecture pins the session with Hermes' session_affinity_header (v0.22.5). The
        # installed Hermes v0.14 has no such option but keeps a query string on base_url for every
        # call, auxiliary ones included, so ?sh_session=<id> is accepted as well (ADR-13).
        header_session = request.headers.get("x-sh-session")
        session_id = header_session or request.query_params.get("sh_session", "")
        if not _SESSION_RE.match(session_id) or len(session_id) > 100:
            raise GatewayError(400, "SH_SESSION_REQUIRED", "a session id is required: X-SH-Session header "
                               "or ?sh_session= on the base URL", type_="invalid_request_error")
        try:
            body = await request.json()
        except json.JSONDecodeError:
            raise GatewayError(400, "SH_BAD_JSON", "request body is not JSON", type_="invalid_request_error")
        if not isinstance(body, dict):
            raise GatewayError(400, "SH_BAD_JSON", "request body must be a JSON object", type_="invalid_request_error")
        if not header_session:
            session_id = conversation_session(session_id, body.get("messages"))

        turn = await gw().prepare(body, session_id, request.headers.get("x-sh-turn"))
        events = gw().execute(turn)
        first = await events.__anext__()  # errors before the first event become HTTP errors
        headers = {"x-sh-request-id": turn.request_id, "x-sh-lane": turn.lane, "x-sh-level": turn.level.name}
        if body.get("stream"):
            include_usage = bool((body.get("stream_options") or {}).get("include_usage"))
            return StreamingResponse(_sse(turn, first, events, include_usage), media_type="text/event-stream",
                                     headers=headers)
        return JSONResponse(await _collect(turn, first, events), headers=headers)

    return app


def conversation_session(runtime_session: str, messages) -> str:
    """Per-conversation session id under a runtime-level id (``?sh_session=`` on Hermes's base URL).

    Hermes v0.14 cannot send a per-conversation header, so one runtime would otherwise share one
    session, and one vault and one level, across all its conversations: after a Secret turn,
    every later conversation would stay local. Hermes resends each conversation from its first
    user message, so a hash of that message identifies the conversation. Calls without it, such
    as some auxiliary calls, get their own session; a new session is always classified on its
    full content, so this never lowers protection (ADR-13).
    """
    first = next((m.get("content") for m in messages or [] if isinstance(m, dict) and m.get("role") == "user"), None)
    if isinstance(first, list):
        first = "\n".join(p.get("text", "") for p in first if isinstance(p, dict))
    digest = hashlib.sha256(str(first or "").encode("utf-8")).hexdigest()[:12]
    return f"{runtime_session}.{digest}"


# ---------------------------------------------------------------- response rendering

def _chunk(turn: PreparedTurn, model: str, delta: dict, finish: str | None = None) -> str:
    payload = {"id": f"chatcmpl-{turn.request_id}", "object": "chat.completion.chunk", "created": int(time.time()),
               "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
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
                yield _chunk(turn, model, {"tool_calls": [{"index": tool_index, "id": ev.id, "type": "function",
                                                           "function": {"name": ev.name, "arguments": ev.arguments}}]})
                tool_index += 1
            elif isinstance(ev, StreamFailed):
                err = {"error": {"type": "provider_error", "code": ev.code, "message": ev.message,
                                 "request_id": turn.request_id}}
                yield f"data: {json.dumps(err)}\n\n"
                break
            elif isinstance(ev, Done):
                model = ev.model
                yield _chunk(turn, model, {}, ev.finish_reason)
                if include_usage:
                    usage = {"prompt_tokens": ev.input_tokens, "completion_tokens": ev.output_tokens,
                             "total_tokens": ev.input_tokens + ev.output_tokens}
                    yield ("data: " + json.dumps({"id": f"chatcmpl-{turn.request_id}", "object": "chat.completion.chunk",
                                                  "created": int(time.time()), "model": model, "choices": [],
                                                  "usage": usage}) + "\n\n")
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
            raise GatewayError(502, ev.code, ev.message, type_="provider_error", retryable=True, request_id=turn.request_id)
        elif isinstance(ev, Done):
            done = ev
    message: dict = {"role": "assistant", "content": "".join(text) or None}
    if calls:
        message["tool_calls"] = calls
    if thinking:
        message["reasoning_content"] = "".join(thinking)
    return {"id": f"chatcmpl-{turn.request_id}", "object": "chat.completion", "created": int(time.time()),
            "model": done.model if done else MODEL_ID,
            "choices": [{"index": 0, "message": message, "finish_reason": done.finish_reason if done else "stop"}],
            "usage": {"prompt_tokens": done.input_tokens if done else 0,
                      "completion_tokens": done.output_tokens if done else 0,
                      "total_tokens": (done.input_tokens + done.output_tokens) if done else 0}}


async def _purge_loop(gw: Gateway, every_s: float = 600.0) -> None:
    """Retention jobs: drop expired vaults (24 h) and request metadata (30 days)."""
    while True:
        await asyncio.sleep(every_s)
        dropped = gw.vaults.purge_expired()
        gw.prune_sent()
        purged = gw.audit.purge()
        if dropped or purged:
            log.info("retention purge: %d vaults, %d requests", dropped, purged)


def main() -> None:  # pragma: no cover - CLI entry point
    import os

    import uvicorn

    logging.basicConfig(level=os.environ.get("SH_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(create_app(), host=os.environ.get("SH_HOST", "127.0.0.1"), port=int(os.environ.get("SH_PORT", "8787")))


if __name__ == "__main__":  # pragma: no cover
    main()
