"""HTTP layer: the OpenAI-compatible endpoint Hermes is pinned to (interface I4).

POST /v1/chat/completions        streamed (SSE) or not; Bearer key; session from X-SH-Session,
                                 ?sh_session= or /s/<id>/v1 (ADR-13, ADR-24)
GET  /v1/models                  the single model id Hermes sees
POST /v1/documents               read uploaded files into labelled text, locally (sh-docs, I2);
                                 ?mode=async: queue one file, 202 {doc_id, job_id}
GET  /v1/documents/<doc_id>      status and result of a queued file (secure_hermes.attachments.upload)
GET  /admin/sessions/<id>/requests   content-free receipts of the caller's own session
GET  /admin/sessions/<id>/thinking   the model's reasoning for the caller's own session, restored
POST /admin/kill-switch/reset    re-enable egress after a tripped kill switch (operator key only)
GET  /admin/audit/export         content-free audit events as NDJSON for a SIEM (operator key only)
GET  /metrics                    content-free Prometheus metrics (loopback service, no key)
GET  /healthz, /readyz           liveness; readiness of NER, local model and policy, and whether the
                                 on-device model answers when one is configured (content-free)

Sessions are scoped by the client key and split per conversation (secure_hermes.sessions, ADR-26).
Chat and document requests pass admission control first (secure_hermes.admission, ADR-34).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import weakref
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import cast
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.datastructures import UploadFile
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from . import __version__
from .admission import Admission, AdmissionRefused, Ticket
from .attachments import runtime as docs_runtime
from .attachments import upload as doc_upload
from .attachments.convert import Transcriber
from .attachments.extract import Limits
from .attachments.jobs import DocumentJobs
from .attachments.service import DocumentService, render
from .attachments.types import AttachmentError
from .attachments.vision import ImageReader
from .audit import REVIEW_VERDICTS, AuditStore
from .backup import periodic_backup
from .config import Settings, load_settings
from .device_model import DeviceLocalModel, DeviceModel
from .egress import CloudEgress
from .gateway import Done, Gateway, GatewayError, PreparedTurn, ReasonOut, StreamFailed, TextOut, ToolOut
from .guard import EgressGuard
from .levels import Level
from .local_model import LocalModel
from .metrics import CONTENT_TYPE as METRICS_CONTENT_TYPE
from .offline import OfflineCloud, OfflineLocal
from .policy import Decision, Policy, PolicySigners
from .retention import UPLOADS_TTL_S, WORKSPACE_TTL_S, purge_hermes_sessions, purge_older_than, purge_webui_chats
from .sanitizer.dictionary import Allowlist, Dictionary
from .sanitizer.ner import DisabledNer, GlinerDetector
from .sanitizer.pipeline import Sanitizer
from .sanitizer.quasi import QuasiIdentifiers
from .sessions import (
    conversation_session,
    owner_of,
    same_key,
    scoped,
    take_conversation_marker,
    take_user_marker,
    unscoped,
    user_folder,
)
from .textnorm import strict_json
from .tracing import TurnTracer, current_request
from .vault import VaultStore

log = logging.getLogger("secure_hermes")
_SESSION_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
MODEL_ID = "secure-hermes"
# A chat request carries its attachments inline (base64): room for one file of the document
# service's size limit, encoded, with its conversation. Larger bodies are refused unread (413).
MAX_CHAT_BODY = 2 * Limits().max_bytes


def build_gateway(settings: Settings) -> Gateway:
    """Wire the components (composition root)."""
    signers = None
    if settings.policy_signers is not None:
        signers = PolicySigners(
            settings.policy_signers, settings.policy_path.parent / "policy.sigs", settings.policy_min_signers
        )
    policy = Policy(settings.policy_path, signers=signers)
    dictionary = Dictionary(settings.dictionary_dir)
    allowlist = Allowlist(settings.allowlist_path)
    ner = GlinerDetector(settings.ner_model, settings.ner_threshold) if settings.ner_enabled else DisabledNer()
    device = _device_model(settings)
    core42: LocalModel | None = None
    local: LocalModel
    egress: CloudEgress
    if settings.offline:  # simulated model services (secure_hermes.offline); never for evaluations
        # Stand-ins with the same methods, not subclasses: typed as the clients they replace.
        local, egress = cast(LocalModel, OfflineLocal()), cast(CloudEgress, OfflineCloud())
        reader = ImageReader(local.complete, settings.local_vision_deployment)
    else:
        # Local answers on Azure Foundry's gpt-5.6-sol (UAE North) when models.json says so (ADR-40):
        # it answered 8 of the 12 Secret level-set requests to gpt-5.1's 6 on 10 Dec.
        core42 = LocalModel(
            settings.local,
            settings.local_detect_deployment,
            settings.local_answer_deployment,
            settings.local_timeout_s,
            answer_endpoint=settings.cloud if settings.local_answer_provider == "foundry" else None,
            answer_provider=settings.local_answer_provider,
        )
        egress = CloudEgress(
            settings.cloud,
            settings.cloud_models,
            connect_s=settings.egress_connect_s,
            first_token_s=settings.egress_first_token_s,
            total_s=settings.egress_total_s,
        )
        # The local lane (ADR-40): Core42 by default; the on-device model when SH_LOCAL_LANE=device
        # (ADR-36). Images follow the lane: the device reads them only when it is the lane and has a
        # vision projector. Sovereign turns use the device either way (Gateway._device_documents).
        on_device = settings.local_lane == "device" and device is not None
        local = DeviceLocalModel(device, settings.device_assess_timeout_s) if on_device and device else core42
        if on_device and device is not None and settings.device_vision:
            reader = ImageReader(device.vision_complete, device.model_name)
        else:
            reader = ImageReader(core42.complete, settings.local_vision_deployment)
    documents = DocumentService(
        policy,
        reader,
        Transcriber(settings.transcription_model),
        runtime=docs_runtime.configure(settings.doc_isolation, settings.clamd_url, settings.doc_parse_timeout_s),
    )
    gateway = Gateway(
        settings,
        policy,
        Sanitizer(
            policy,
            dictionary,
            allowlist,
            ner,
            local,
            quasi=QuasiIdentifiers.from_file(settings.policy_path.parent / "quasi_identifiers.json"),
        ),
        EgressGuard(policy, dictionary, allowlist, ner, settings.guard_ner_threshold),
        egress,
        local,
        VaultStore(settings.vault_ttl_s),
        AuditStore(settings.db_path),
        documents,
        device,
    )
    if device is not None:
        device.metrics = gateway.metrics  # local-stage times and prefix-cache use (content-free)
    if settings.otel_endpoint:  # one content-free trace per turn (ADR-38)
        gateway.tracer = TurnTracer.from_endpoint(settings.otel_endpoint, settings.release_id)
        for client in (device, core42):  # their calls become spans under the model call
            if client is not None:
                client.tracer = gateway.tracer
    return gateway


def _device_model(settings: Settings) -> DeviceModel | None:
    """The on-device model for Sovereign turns (ADR-33), when ``SH_DEVICE_MODEL_URL`` is set. It is
    a real server on this machine, so it is used in offline mode too."""
    if not settings.device_model_url:
        return None
    host = urlsplit(settings.device_model_url).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("SH_DEVICE_MODEL_URL points at %s, not this machine: Sovereign turns will go there", host)
    return DeviceModel(
        settings.device_model_url,
        settings.device_model_name,
        settings.device_timeout_s,
        parallel=settings.device_parallel,
    )


def create_app(gateway: Gateway | None = None, settings: Settings | None = None) -> FastAPI:
    """The gateway's HTTP app. The gateway is built in the lifespan (or injected, for tests)."""
    access = _Access()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        gw = gateway or build_gateway(settings or load_settings())
        access.gateway = gw
        access.admission = Admission(gw.policy, gw.audit, gw.metrics)
        await asyncio.to_thread(gw.sanitizer.ner.load)  # load GLiNER before taking traffic
        if isinstance(gw.local, DeviceLocalModel):  # ADR-36: pay the device model's cold start now
            log.info("local lane: %s on this device (%s)", gw.local.device.model_name, gw.local.device.base_url)
            await gw.local.warm()
        # Requests a crash or kill left mid-way end as CRASHED, so none stays open forever and a
        # retry with the same turn id can link to them (architecture §F "Checkpoints").
        recovered = await asyncio.to_thread(gw.audit.recover_interrupted)
        if recovered:
            log.warning("recovered %d request(s) a previous run left unfinished", len(recovered))
            for _, code in recovered:
                gw.metrics.inc("sh_requests_recovered_total", stage=code.removeprefix("interrupted_"))
        if await asyncio.to_thread(gw.restore_kill_switch):
            log.critical("SECURITY: the kill switch tripped before this start and was not reset: still tripped")
        purge = asyncio.create_task(_purge_loop(gw))
        jobs_db = gw.settings.doc_jobs_path or gw.settings.db_path.with_name("documents.db")
        app.state.doc_jobs = DocumentJobs(jobs_db, lambda: gw.documents, job_timeout_s=gw.settings.doc_parse_timeout_s)
        app.state.doc_jobs.start()  # the asynchronous upload's workers (I2)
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
            await app.state.doc_jobs.close()
            await gw.egress.aclose()
            await gw.local.aclose()
            if gw.device is not None:
                await gw.device.aclose()
            if gw.documents is not None:
                await gw.documents.reader.aclose()
            await asyncio.to_thread(gw.tracer.shutdown)  # flush the last spans
            gw.audit.close()

    app = FastAPI(title="Secure Hermes gateway", version=__version__, lifespan=lifespan)

    @app.exception_handler(GatewayError)
    async def _gateway_error(_: Request, exc: GatewayError):
        access.count_refusal(exc.code)
        headers = {"Retry-After": str(exc.retry_after)} if isinstance(exc, AdmissionRefused) else None
        return JSONResponse(exc.body(), status_code=exc.status, headers=headers)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        # A bug, not a policy decision: the client gets the same typed JSON error shape as every
        # other failure, and the traceback goes to the log (no request content is logged).
        log.exception("unhandled %s on %s %s", type(exc).__name__, request.method, request.url.path)
        access.count_refusal("SH_INTERNAL")
        return JSONResponse(
            GatewayError(500, "SH_INTERNAL", "internal gateway error", type_="server_error").body(), status_code=500
        )

    _health_routes(app, access)
    _session_routes(app, access)
    _document_routes(app, access)
    _operator_routes(app, access)
    _observability_routes(app, access)
    _chat_routes(app, access)
    return app


class _Access:
    """The running gateway and who is calling: runtime keys (owners of sessions) and operator keys."""

    gateway: Gateway | None = None
    admission: Admission | None = None

    def gw(self) -> Gateway:
        """The running gateway; an error if the app is used outside its lifespan."""
        if self.gateway is None:
            raise RuntimeError("the gateway is built in the app lifespan; use the app inside it")
        return self.gateway

    async def admit(self, route: str, owner: str, user: str | None = None) -> Ticket:
        """An in-flight slot for this caller, after a short wait if the gateway is busy, or a 429
        (secure_hermes.admission, ADR-34)."""
        if self.admission is None:
            raise RuntimeError("the gateway is built in the app lifespan; use the app inside it")
        return await self.admission.admit_waiting(route, owner, user)

    def count_refusal(self, code: str) -> None:
        """Count a refused request in the metrics, by its error code."""
        if self.gateway is not None:
            self.gateway.metrics.inc("sh_refusals_total", code=code)

    @staticmethod
    def bearer(request: Request) -> str:
        """The key in the request's ``Authorization: Bearer`` header, or "" without one."""
        header = request.headers.get("authorization", "")
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def client_owner(self, request: Request) -> str:
        """The caller's owner id if it holds a gateway (runtime) key; else a 401."""
        key = self.bearer(request)
        if not (key and any(same_key(key, k) for k in self.gw().settings.gateway_keys)):
            raise GatewayError(401, "SH_UNAUTHORIZED", "invalid gateway key", type_="authentication_error")
        return owner_of(key)

    def require_operator(self, request: Request) -> None:
        """A runtime key is refused: the agent holding it runs tools (ADR-26)."""
        key, admin = self.bearer(request), self.gw().settings.admin_keys
        if not admin:
            raise GatewayError(
                403,
                "SH_ADMIN_DISABLED",
                "set SH_ADMIN_KEYS and restart the gateway to allow the operator endpoints (kill-switch "
                "reset, audit export); a restart alone does not reset a tripped kill switch",
                type_="permission_error",
            )
        if not (key and any(same_key(key, k) for k in admin)):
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
        if g.documents is not None:  # informational too: parse isolation mode, malware scanner on/off/down
            checks["documents"] = await g.documents.runtime.readiness()
        mode = "offline-simulated" if g.settings.offline else "live"
        try:
            doc = g.policy.current()
        except Exception:  # noqa: BLE001 - any policy load error means not ready
            checks["policy"] = False
        else:
            checks["policy_version"] = doc.version
        if g.settings.policy_signers is not None:
            # Two-person rule (ADR-37): who approved the version in force.
            checks["policy_signed_by"] = list(g.policy.signed_by)
        if g.settings.policy_signers is not None or g.policy.rejected:
            # Why the file on disk is not in force: unsigned, unreadable or not a valid policy
            # (ADR-41). The gateway stays ready: the last good version keeps working.
            checks["policy_rejected"] = g.policy.rejected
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

    @app.post("/admin/sessions/{session_id}/review")
    async def review_answer(session_id: str, request: Request):
        """Human approval (architecture §F): an answer is a draft until its user reviews it.

        ``{"message": id, "verdict": "draft", "requests": [...], "answer_sha256": h}`` records a
        draft (the portal, when an answer finishes); ``{"message": id, "verdict": "approved" |
        "local_requested" | "rejected", "answer_sha256": h}`` records the user's verdict, and
        approving text that differs from the draft is recorded as "edited". Only hashes, ids and
        verdicts are stored. A review never authorises egress: Secret egress needs a task type the
        data owner approved in policy, never a click."""
        owner = access.client_owner(request)
        try:
            body = strict_json(await request.body())
        except (ValueError, RecursionError) as exc:
            raise GatewayError(400, "SH_BAD_REQUEST", "body is not JSON") from exc
        if not isinstance(body, dict):
            raise GatewayError(400, "SH_BAD_REQUEST", "body must be a JSON object")
        message, verdict, digest = body.get("message"), body.get("verdict"), body.get("answer_sha256")
        if not (isinstance(message, str) and 0 < len(message) <= 128):
            raise GatewayError(400, "SH_BAD_REQUEST", "message must be the answer's id (1-128 characters)")
        if digest is not None and not (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise GatewayError(400, "SH_BAD_REQUEST", "answer_sha256 must be a SHA-256 in hex")
        ref = hashlib.sha256(f"message:{message}".encode()).hexdigest()[:32]  # the id itself is not kept
        session = scoped(owner, _session_param(session_id))
        gw = access.gw()
        if verdict == "draft":
            ids = body.get("requests")
            if not (isinstance(ids, list) and 0 < len(ids) <= 64 and all(isinstance(i, str) for i in ids)):
                raise GatewayError(400, "SH_BAD_REQUEST", "requests must list the answer's request ids (1-64)")
            if not digest:
                raise GatewayError(400, "SH_BAD_REQUEST", "a draft needs answer_sha256")
            count = await asyncio.to_thread(gw.audit.draft_answer, ref, session, ids, digest)
            if count:
                gw.metrics.inc("sh_answer_reviews_total", verdict="draft")
            return {"verdict": "draft", "requests": count}
        if verdict not in REVIEW_VERDICTS:
            raise GatewayError(400, "SH_BAD_REQUEST", f"verdict must be draft or one of {', '.join(REVIEW_VERDICTS)}")
        recorded = await asyncio.to_thread(gw.audit.review_answer, ref, session, verdict, digest)
        if recorded is None:
            raise GatewayError(404, "SH_NOT_FOUND", "no draft answer with this id in this session")
        gw.metrics.inc("sh_answer_reviews_total", verdict=recorded)
        return {"verdict": recorded}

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
        owner = access.client_owner(request)
        service = access.gw().documents
        if service is None:
            raise GatewayError(503, "SH_DOCS_DISABLED", "the document service is not configured")
        # A file attached with the Sovereign switch on (the front ends send this header) is read
        # like the turn it belongs to: on this machine only, never by the off-device vision model.
        sovereign = request.headers.get("x-sh-sovereign", "").strip().lower() in ("1", "true")
        if sovereign:
            service = access.gw().device_documents
            if service is None:
                raise GatewayError(
                    503,
                    "SH_LOCAL_ONLY_UNAVAILABLE",
                    "Sovereign attachments are read on this machine with the on-device model, and none is "
                    "running. The files were not read, and nothing was sent to any model.",
                    retryable=True,
                )
        ticket = await access.admit("documents", owner)  # before the upload is read: a 50 MB body is work
        try:
            if doc_upload.wants_async(request) and not sovereign:  # the queue's workers use the default reader
                return await doc_upload.submit(request, request.app.state.doc_jobs, owner, service.limits().max_bytes)
            return await _read_documents(request, service)
        finally:
            ticket.release()

    @app.get("/v1/documents/{doc_id}")
    async def document_status(doc_id: str, request: Request):
        """A queued document's status, and its text once read (asynchronous I2); the caller's own only."""
        return await doc_upload.status(request.app.state.doc_jobs, access.client_owner(request), doc_id)


async def _read_documents(request: Request, service: DocumentService) -> dict:
    """The body of POST /v1/documents, inside its admission slot."""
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
                raise AttachmentError(413, "SH_DOC_TOO_LARGE", f"{f.filename}: over the {limit // 1_000_000} MB limit")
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


EXPORT_MAX = 5000


def _observability_routes(app: FastAPI, access: _Access) -> None:
    @app.get("/metrics")
    async def metrics():
        """Prometheus metrics (ADR-34). Content-free: fixed label vocabularies, no principal,
        session or text; the gateway listens on loopback, so no key is asked for."""
        g = access.gw()
        g.metrics.set("sh_kill_switch_tripped", 1 if g.kill_switch_tripped else 0)
        policy_version = "unloadable"
        try:
            doc = g.policy.current()
            policy_version = doc.version
            g.metrics.set("sh_egress_enabled", 1 if doc.egress_enabled else 0)
        except Exception:  # noqa: BLE001 - a broken policy file must not hide the other metrics
            log.error("metrics: the policy file does not load")
        g.metrics.clear("sh_build_info")
        mode = "offline-simulated" if g.settings.offline else "live"
        g.metrics.set("sh_build_info", 1, release=g.settings.release_id, policy_version=policy_version, mode=mode)
        return Response(g.metrics.render(), media_type=METRICS_CONTENT_TYPE)

    @app.get("/admin/audit/export")
    async def audit_export(request: Request, since: float = 0.0, after_id: int = 0, limit: int = 1000):
        """Operator only: the content-free audit events after ``since`` (Unix time) and event
        ``after_id``, as NDJSON in hash-chain order with each event's hash and previous hash, then
        a last line ``{"chain_ok": ..., "count": n}`` from verifying the whole chain. For a SIEM
        forwarder (scripts/siem_export.py, ADR-34)."""
        access.require_operator(request)
        if not 1 <= limit <= EXPORT_MAX:
            raise GatewayError(
                400, "SH_BAD_LIMIT", f"limit must be between 1 and {EXPORT_MAX}", type_="invalid_request_error"
            )
        events, chain_ok = access.gw().audit.export(since, after_id, limit)
        if not chain_ok:
            log.critical("SECURITY: the audit hash chain does not verify (an audit row was altered or removed)")
        return Response(audit_ndjson(events, chain_ok), media_type="application/x-ndjson")


def audit_ndjson(events: list[dict], chain_ok: bool) -> str:
    """The export's body: one event per line (with an ISO 8601 ``time`` beside ``ts`` for the
    forwarder), then the trailer ``{"chain_ok": ..., "count": n}``."""
    lines = [
        json.dumps(
            {**e, "time": datetime.fromtimestamp(e["ts"], UTC).isoformat(timespec="milliseconds")},
            separators=(",", ":"),
        )
        for e in events
    ]
    lines.append(json.dumps({"chain_ok": chain_ok, "count": len(events)}, separators=(",", ":")))
    return "\n".join(lines) + "\n"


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


async def _capped_body(request: Request) -> bytes:
    """The raw request body, refused with 413 once it passes MAX_CHAT_BODY: the size is checked
    while the body arrives, so an oversized request is never held in memory or parsed."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_CHAT_BODY:
        raise _body_too_large()
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_CHAT_BODY:
            raise _body_too_large()
        chunks.append(chunk)
    return b"".join(chunks)


def _body_too_large() -> GatewayError:
    return GatewayError(
        413,
        "SH_BODY_TOO_LARGE",
        f"the request body is over {MAX_CHAT_BODY // 2**20} MiB. Nothing was read or sent.",
        type_="invalid_request_error",
    )


def _shape_problem(messages: list) -> str | None:
    """What is wrong with the messages' shape, if anything. The code after this point looks up each
    ``role`` and content-part ``type`` in sets and reads tool calls as objects, so a list or an
    object in their place raised TypeError there (a 500). Their text is checked by the sanitizer."""
    for i, message in enumerate(messages):
        if not isinstance(message, dict) or not isinstance(message.get("role"), str):
            return f"message {i} must be an object with a role"
        content = message.get("content")
        if not (content is None or isinstance(content, str | list)):
            return f"message {i}: content must be text or a list of parts"
        for part in content if isinstance(content, list) else ():
            if isinstance(part, dict) and not isinstance(part.get("type", ""), str):
                return f"message {i}: a content part's type must be a string"
            if isinstance(part, dict) and not isinstance(part.get("text", ""), str):
                return f"message {i}: a content part's text must be a string"
        calls = message.get("tool_calls")
        if calls is not None and not (isinstance(calls, list) and all(_is_tool_call(c) for c in calls)):
            return f"message {i}: tool_calls must be a list of tool calls"
    return None


def _is_tool_call(call: object) -> bool:
    """Whether ``call`` has the shape of an assistant tool call: an object whose ``id`` and
    ``type`` are strings and whose ``function`` is an object with a string name and arguments."""
    if not isinstance(call, dict) or not isinstance(call.get("type", ""), str):
        return False
    function = call.get("function", {})
    return (
        isinstance(call.get("id", ""), str)
        and isinstance(function, dict)
        and isinstance(function.get("name", ""), str)
        and isinstance(function.get("arguments", ""), str)
    )


async def _json_body(request: Request) -> dict:
    """The request body as a JSON object; anything else is a 400 (adversarial test, 2026-11-12:
    deep nesting raised RecursionError and a lone surrogate failed later on encoding, both 500s)."""
    raw = await _capped_body(request)
    try:
        body = strict_json(raw)
    except UnicodeEncodeError as exc:  # a \uD800-\uDFFF escape that is not half of a surrogate pair
        raise GatewayError(
            400, "SH_BAD_JSON", "request body has a lone surrogate (invalid Unicode)", type_="invalid_request_error"
        ) from exc
    except (ValueError, RecursionError) as exc:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        raise GatewayError(400, "SH_BAD_JSON", "request body is not JSON", type_="invalid_request_error") from exc
    if not isinstance(body, dict):
        raise GatewayError(400, "SH_BAD_JSON", "request body must be a JSON object", type_="invalid_request_error")
    if not isinstance(body.get("messages"), list):
        raise GatewayError(400, "SH_BAD_MESSAGES", "messages must be a list", type_="invalid_request_error")
    if (problem := _shape_problem(body["messages"])) is not None:
        raise GatewayError(400, "SH_BAD_MESSAGES", problem, type_="invalid_request_error")
    return body


def _chat_routes(app: FastAPI, access: _Access) -> None:
    @app.post("/v1/chat/completions")
    @app.post("/s/{path_session}/v1/chat/completions")
    async def chat_completions(request: Request, path_session: str = ""):
        t0 = time.perf_counter()
        owner = access.client_owner(request)
        session_id, from_header = _client_session(request, path_session)
        body = await _json_body(request)
        conversation = take_conversation_marker(body.get("messages"))  # removed before anything reads them
        user = take_user_marker(body.get("messages"))  # a signed-in user's folder (ADR-32)
        gw = access.gw()
        # Admission (ADR-34): the principal is the key's owner and the signed-in user, if any. The
        # slot is held until the answer ends; a stream releases it when it ends or the client goes.
        ticket = await access.admit("chat", owner, user)
        turn: PreparedTurn | None = None

        def finish() -> None:
            if ticket.release() and turn is not None:
                gw.metrics.observe("sh_request_duration_seconds", time.perf_counter() - t0, lane=turn.lane)
                # A client that left mid-answer: the stream is closed without its last event, so
                # the request would read as in flight until the next start.
                gw.end_abandoned(turn)

        streaming = False
        try:
            if not from_header:
                session_id = conversation_session(session_id, body.get("messages"), conversation)
            turn = await gw.prepare(
                body,
                scoped(owner, session_id),
                request.headers.get("x-sh-turn"),
                workspace_scope=user_folder(user) if user else None,
                trace_headers={k: v for k in ("traceparent", "tracestate") if (v := request.headers.get(k))},
            )
            gw.metrics.inc("sh_requests_total", lane=turn.lane, level=turn.level.name, decision=_decision(turn))
            events = gw.execute(turn)
            first = await events.__anext__()  # errors before the first event become HTTP errors
            headers = {"x-sh-request-id": turn.request_id, "x-sh-lane": turn.lane, "x-sh-level": turn.level.name}
            if body.get("stream"):
                options = body.get("stream_options")
                include_usage = isinstance(options, dict) and bool(options.get("include_usage"))
                response = _AdmittedStream(
                    _sse(turn, first, events, include_usage, gw),
                    finish,
                    media_type="text/event-stream",
                    headers=headers,
                )
                streaming = True
                return response
            return JSONResponse(await _collect(turn, first, events), headers=headers)
        except GatewayError:
            raise  # a refusal: its own checkpoint is already written
        except Exception:
            # A bug: the request must still reach a terminal state, or its record reads as in
            # flight until the next start. The handler above answers 500 and logs the traceback.
            gw.fail_unexpected(turn.request_id if turn else current_request.get())
            raise
        finally:
            if not streaming:
                finish()


def _decision(turn: PreparedTurn) -> str:
    """The policy decision a prepared turn was routed by (sh.sanitize/1 ``decision``)."""
    if turn.lane == "local":
        return Decision.LOCAL_ONLY.value
    return (Decision.GUARDED_EGRESS if turn.level == Level.OPEN else Decision.MASKED_EGRESS).value


class _AdmittedStream(StreamingResponse):
    """A streamed answer that holds its admission slot until the stream ends, fails or the client
    disconnects: ``on_close`` runs in a finally around the whole response. If the response is
    dropped without ever being sent, the weakref finaliser releases the slot instead; ``on_close``
    must therefore be idempotent (``Ticket.release`` is)."""

    def __init__(self, content, on_close: Callable[[], None], **kwargs):
        super().__init__(content, **kwargs)
        self._on_close = on_close
        weakref.finalize(self, on_close)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        except ClientDisconnect:  # ASGI 2.4 servers: a write after the client left; nothing to answer
            log.info("client disconnected mid-stream")
        finally:
            self._on_close()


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


async def _sse(turn: PreparedTurn, first, events, include_usage: bool, gw: Gateway):
    """The answer's events as Chat Completions stream chunks. The response has started, so a failure
    from here on is reported in the stream, as an error frame before ``[DONE]``."""
    model, metrics = MODEL_ID, gw.metrics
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
                metrics.inc("sh_refusals_total", code=ev.code)
                err = {
                    "error": {
                        "type": "provider_error",
                        "code": ev.code,
                        "param": None,  # the API's Error object requires it (tests/test_contract.py)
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
        metrics.inc("sh_refusals_total", code=exc.code)
        yield f"data: {json.dumps(exc.body())}\n\n"
    except Exception as exc:  # a bug mid-stream: end with a typed error frame, not a dead socket
        log.exception("unhandled %s while streaming request %s", type(exc).__name__, turn.request_id)
        gw.fail_unexpected(turn.request_id)
        metrics.inc("sh_refusals_total", code="SH_INTERNAL")
        internal = GatewayError(
            500, "SH_INTERNAL", "internal gateway error", type_="server_error", request_id=turn.request_id
        )
        yield f"data: {json.dumps(internal.body())}\n\n"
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
    # "refusal" and "logprobs" are required by the API's schema, null here (tests/test_contract.py).
    message: dict = {"role": "assistant", "content": "".join(text) or None, "refusal": None}
    if calls:
        message["tool_calls"] = calls
    if thinking:
        message["reasoning_content"] = "".join(thinking)
    finish = done.finish_reason if done else "stop"
    return {
        "id": f"chatcmpl-{turn.request_id}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": done.model if done else MODEL_ID,
        "choices": [{"index": 0, "message": message, "finish_reason": finish, "logprobs": None}],
        "usage": {
            "prompt_tokens": done.input_tokens if done else 0,
            "completion_tokens": done.output_tokens if done else 0,
            "total_tokens": (done.input_tokens + done.output_tokens) if done else 0,
        },
    }


def purge_once(gw: Gateway) -> dict[str, int]:
    """One round of the retention jobs (NFR7): vaults and uploads after 24 h, request metadata
    after 30 days, Hermes's workspace files after 30 days without change, Hermes sessions and
    Open WebUI chats after 30 days without activity."""
    counts = {
        "vaults": gw.vaults.purge_expired(),
        "requests": gw.audit.purge(),
        "uploads": purge_older_than(gw.settings.uploads_dir, UPLOADS_TTL_S),
        "workspace": purge_older_than(gw.settings.workspace_dir, WORKSPACE_TTL_S),
        "hermes_sessions": purge_hermes_sessions(gw.settings.hermes_state_db, gw.settings.hermes_history_ttl_s),
        "webui_chats": purge_webui_chats(gw.settings.webui_db, gw.settings.webui_chat_ttl_s),
    }
    if gw.settings.backup_every_s > 0 and str(gw.settings.db_path) != ":memory:":
        # The nightly encrypted backup (§K), next to the database: var/backups with the key in
        # var/keys for the default var/dev.db, as make backup. A failure never stops the purge.
        db = gw.settings.db_path
        try:
            made = periodic_backup(
                db, gw.settings.backup_every_s, db.parent / "backups", db.parent / "keys" / "backup.key"
            )
            counts["backup"] = int(made is not None)
        except Exception as exc:  # noqa: BLE001
            log.error("periodic backup failed: %s", type(exc).__name__)
            gw.metrics.inc("sh_backup_failures_total")
    if any(counts.values()):
        log.info("retention purge: %s", counts)
        gw.audit.event("gateway", "retention.purge", None, counts)
    return counts


async def _purge_loop(gw: Gateway, every_s: float = 600.0) -> None:
    """Retention for as long as the gateway runs. One failed pass (a locked database, a full disk)
    is logged and counted, and the next pass runs: an exception here used to end the task, and
    with it retention and the nightly backup, until the next restart."""
    while True:
        await asyncio.sleep(every_s)
        try:
            await asyncio.to_thread(purge_once, gw)
        except Exception as exc:  # one failed pass must not stop the loop
            log.exception("retention purge failed: %s", type(exc).__name__)
            gw.metrics.inc("sh_purge_failures_total")
        gw.prune_sent()  # on the event loop: the map it prunes is written by requests


def main() -> None:  # pragma: no cover - CLI entry point
    """Run the gateway with uvicorn on SH_HOST:SH_PORT (127.0.0.1:8787 by default)."""
    import os

    import uvicorn

    from .config import _otel_endpoint
    from .logship import ship_logs

    logging.basicConfig(
        level=os.environ.get("SH_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    # Content-free log records to the collector, beside the file (ADR-38).
    ship_logs(_otel_endpoint(), "gateway", os.environ.get("SH_RELEASE_ID") or "dev")
    uvicorn.run(create_app(), host=os.environ.get("SH_HOST", "127.0.0.1"), port=int(os.environ.get("SH_PORT", "8787")))


if __name__ == "__main__":  # pragma: no cover
    main()
