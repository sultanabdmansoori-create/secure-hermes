"""sh-portal: the Secure Hermes web app, on the AIN Agentic Platform's Assistant UI/UX (ADR-16).

    browser ──I1──> portal (this app) ──I3──> Hermes API server :8642 ──I4──> gateway :8787 ──> cloud
                         └──I2──> gateway /v1/documents (attachments, read locally)

A thin backend-for-frontend; the browser never sees a key:

* ``POST /api/chat``      relays a conversation to Hermes and streams the answer (SSE). ``mode``
                          picks Agent (tools, deliverables) or Chat (direct answers); ``sovereign``
                          keeps the turn on the local lane (``[[SH-LOCAL-ONLY]]``).
* ``POST /api/upload``    reads attachments of any type through the gateway's document service.
* ``GET  /api/receipts``  the gateway's content-free record of each model call, plus the masked
                          text that left: the "How was this built?" panel.
* ``GET  /api/thinking``  the cloud model's reasoning summaries, restored locally by the gateway
                          (ADR-21). The page polls it during a turn and shows it with Hermes's
                          live tool steps (``hermes.tool.progress``), as the thinking block.
* ``POST /api/review``    human approval: records an answer as a draft and the user's verdict on it
                          (approved, edited, local answer requested); hashes and ids only.
* ``GET  /api/library``   lists the files Hermes wrote with its own file tools in its workspace
                          (``var/workspace``), for download: the Library. Hermes produces the outputs;
                          the portal only shows them.

Multi-user front ends (Open WebUI, ADR-32) use the same API as a service: they send the portal's
service key (``SH_PORTAL_SERVICE_KEY``) and name the signed-in user (``user``) and the chat
(``conversation``). Everything is then scoped to that user and chat: the gateway session, the
receipts and thinking, and the Library (``var/workspace/users/<id>/``), and the gateway confines
the agent's file tools to that folder. ``inline: true`` on ``/api/chat`` adds the restored thinking
and the receipts to the stream itself, so a service client needs one call per turn.
``GET /api/service/hello?nonce=…`` answers ``HMAC(service key, nonce)``: the pipe checks it before it
sends the key or any text, so a different server on the portal's port while the portal is down
gets nothing.

Not built here: login (Open WebUI provides it in front of this API), per-user Hermes runtimes, and
server-side chat history for the classic page (its chats live in the browser's local storage on
this machine; "Temporary" chats are not kept).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.datastructures import UploadFile  # what request.form() yields (FastAPI's is a subclass)

from .. import __version__
from ..attachments.extract import Limits
from ..config import REPO_ROOT
from ..sessions import (
    CONVERSATION_ID_RE,
    CONVERSATION_MARKER,
    USER_ID_RE,
    USER_MARKER,
    conversation_session,
    same_key,
    user_folder,
)
from ..textnorm import strict_json

log = logging.getLogger("secure_hermes.portal")
STATIC = Path(__file__).parent / "static"
_ASSETS = {"portal.css": "text/css; charset=utf-8", "portal.js": "text/javascript; charset=utf-8"}
MAX_MESSAGES = 60
MAX_CHARS = 150_000
MAX_UPLOAD = Limits().max_bytes  # the document service's own limits, checked here before relaying
MAX_FILES = Limits().max_files
SERVICE_NAME = "secure-hermes-portal"
NONCE_RE = re.compile(r"^[0-9a-f]{32,128}$")

# "table" used to be in the list of things to save as a file: in the portal on 2026-11-09, "put the
# comparison in a table" became a CSV that the model rewrote until the tool limit (ADR-23).
AGENT_PROMPT = (
    "You are working inside Secure Hermes for a government entity. Values written as [TYPE_n] are "
    "withheld locally and restored for the user; keep them exactly as written. Use your tools when the "
    "user refers to local files. Answer in the chat by default: this portal renders Markdown, so show "
    "tables as Markdown tables. Only when the user asks for a file to keep (for example 'save', "
    "'export', 'as a CSV / Word / Markdown file'), write it once with write_file using just a file name "
    "such as award-brief.md (no folders), then say its name and show the key content; change a file "
    "again only when the user asks. For Word, PDF, Excel, PowerPoint or HTML files use make_file; the "
    "secure-files skill is all you need for it. The docx, pdf, pptx, xlsx and frontend-design skills are "
    "long design references: load one only when the user asks for design advice. There is no terminal. "
    "Answer in the user's language."
)
CHAT_PROMPT = (
    "You are working inside Secure Hermes. Answer directly and concisely in the user's language, without "
    "using tools. Values written as [TYPE_n] are withheld locally; keep them exactly as written."
)
LOCAL_ONLY_MARKER = "[[SH-LOCAL-ONLY]]"
USER_FOLDER_PROMPT = (
    "Files for this user live in the folder {folder}/ of your workspace. Save every file there "
    "(for example {folder}/award-brief.md) and read, search or change files only inside it; any other "
    "path is refused."
)
MAX_SCOPED_CONVERSATION = 64 - 17  # "<user id>-" is prefixed to a scoped chat's id
THINKING_POLL_S = 0.8


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")


@dataclass(frozen=True)
class PortalSettings:
    """Where the portal finds Hermes and the gateway, and the keys it uses for them (never sent to the browser)."""

    hermes_url: str
    hermes_key: str = field(repr=False)
    gateway_url: str
    gateway_key: str = field(repr=False)
    session: str  # the runtime-level gateway session id Hermes uses (?sh_session=)
    workspace: Path = REPO_ROOT / "var" / "workspace"  # Hermes TERMINAL_CWD: where its file tools write
    service_key: str = field(default="", repr=False)  # for multi-user front ends (ADR-32); "" = off
    # Host names the portal answers to (the Host header, without the port). Loopback only by
    # default; SH_PORTAL_HOSTS adds names, e.g. the one a reverse proxy forwards.
    hosts: tuple[str, ...] = LOOPBACK_HOSTS

    @classmethod
    def from_env(cls) -> PortalSettings:
        """The portal's own settings from the environment, else from ``.env``. Only these names are
        read; the provider keys in ``.env`` are never loaded into this process."""
        file = dotenv_values(REPO_ROOT / ".env")

        def get(name: str, default: str = "") -> str:
            return os.environ.get(name) or file.get(name) or default

        missing = [k for k in ("SH_HERMES_API_KEY", "SH_GATEWAY_KEYS", "SH_PORTAL_SESSION") if not get(k)]
        if missing:
            raise RuntimeError(f"portal: missing environment variables {missing} (start it with `make up`)")
        return cls(
            hermes_url=get("SH_HERMES_API_URL", "http://127.0.0.1:8642").rstrip("/"),
            hermes_key=get("SH_HERMES_API_KEY"),
            gateway_url=get("SH_GATEWAY_URL", "http://127.0.0.1:8787").rstrip("/"),
            gateway_key=get("SH_GATEWAY_KEYS").split(",")[0].strip(),
            session=get("SH_PORTAL_SESSION"),
            service_key=get("SH_PORTAL_SERVICE_KEY"),
            hosts=LOOPBACK_HOSTS + tuple(h.strip().lower() for h in get("SH_PORTAL_HOSTS").split(",") if h.strip()),
        )


def _validate(body) -> list[dict]:
    """Only user/assistant text turns from the browser; the portal owns the system prompt."""
    messages = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(messages, list) or not messages or len(messages) > MAX_MESSAGES:
        raise HTTPException(422, f"messages must be a list of 1-{MAX_MESSAGES} turns")
    clean = []
    for m in messages:
        if (
            not isinstance(m, dict)
            or m.get("role") not in ("user", "assistant")
            or not isinstance(m.get("content"), str)
        ):
            raise HTTPException(422, "each message needs role user|assistant and string content")
        if len(m["content"]) > MAX_CHARS:
            raise HTTPException(413, f"a message is longer than {MAX_CHARS:,} characters")
        clean.append({"role": m["role"], "content": m["content"]})
    if clean[-1]["role"] != "user":
        raise HTTPException(422, "the last message must be from the user")
    return clean


def create_portal_app(settings: PortalSettings | None = None, client: httpx.AsyncClient | None = None) -> FastAPI:
    """The portal's HTTP app. Settings come from the environment unless given; tests inject them
    and an upstream client."""
    cfg = settings or PortalSettings.from_env()
    http = client or httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=5.0))
    cfg.workspace.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if client is None:
            await http.aclose()

    app = FastAPI(
        title="Secure Hermes portal",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,  # the browser-facing app publishes no schema; docs/API.md documents it
        lifespan=lifespan,
    )
    _guard_routes(app, cfg.hosts)
    _page_routes(app)
    _status_routes(app, cfg, http)
    _gateway_routes(app, cfg, http)
    _chat_route(app, cfg, http)
    _library_routes(app, cfg)
    return app


# The page loads only its own script and stylesheet; inline style attributes are used, inline
# scripts and event handlers are not. Nothing may frame the portal.
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
_SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


def _guard_routes(app: FastAPI, hosts: tuple[str, ...]) -> None:
    """Security headers on every response, a Host check on every request, and a same-origin check
    on every state-changing call.

    There is no login (the portal binds to 127.0.0.1), so another site open in the same browser
    could otherwise post a chat or an upload to it (CSRF; the architecture's I1 asks for CSRF
    protection). A browser always sends ``Origin`` on a cross-origin POST; it must name this host.

    The Host check closes the other way in: a page on a name the attacker controls, re-pointed at
    127.0.0.1 (DNS rebinding), is same-origin to the browser and could read the chats, files and
    receipts the GET routes return. Its requests carry the attacker's host name, which is refused.
    """

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if _host_name(request.headers.get("host", "")) not in hosts:
            return JSONResponse({"detail": "unknown host"}, status_code=421, headers=_SECURITY_HEADERS)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            fetch_site = request.headers.get("sec-fetch-site")
            host = request.headers.get("host", "")
            if (origin and origin.split("://", 1)[-1] != host) or fetch_site == "cross-site":
                return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        response = await call_next(request)
        for name, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response


def _host_name(host: str) -> str:
    """The Host header without its port, lower-cased ("[::1]:8080" -> "[::1]")."""
    host = host.strip().lower()
    if host.startswith("["):
        return host[: host.find("]") + 1]
    return host.rsplit(":", 1)[0] if ":" in host else host


def _page_routes(app: FastAPI) -> None:
    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/static/{name}")
    async def static_file(name: str):
        """The page's own stylesheet and script; nothing else is served from here."""
        if name not in _ASSETS:
            raise HTTPException(404, "not found")
        return FileResponse(STATIC / name, media_type=_ASSETS[name], headers={"Cache-Control": "no-store"})


def _status_routes(app: FastAPI, cfg: PortalSettings, http: httpx.AsyncClient) -> None:
    @app.get("/api/health")
    async def health():
        out = {"session": cfg.session, "gateway": None, "hermes": False}
        try:
            out["gateway"] = (await http.get(f"{cfg.gateway_url}/readyz", timeout=10)).json()
        except (httpx.HTTPError, ValueError):
            out["gateway"] = {"ready": False}
        try:
            out["hermes"] = (await http.get(f"{cfg.hermes_url}/health", timeout=5)).status_code == 200
        except httpx.HTTPError:
            pass
        return out

    @app.get("/api/service/hello")
    async def service_hello(nonce: str = ""):
        """Prove to a front end that this is the portal holding its service key, without revealing
        the key. Open WebUI's pipe asks before it sends the key or a word of the user's text: when the
        portal is down, another server answering on the same port must receive neither."""
        if not cfg.service_key:
            raise HTTPException(503, "no service key is configured (SH_PORTAL_SERVICE_KEY)")
        if not NONCE_RE.match(nonce):
            raise HTTPException(422, "nonce must be 32-128 lowercase hex characters")
        return {"service": SERVICE_NAME, "proof": service_proof(cfg.service_key, nonce)}

    @app.get("/api/models")
    async def models():
        """What answers: the cloud routes (masked text only) and the local-lane answer model, with
        the provider that model runs at (it receives the request unmasked; ADR-40)."""
        try:
            cfg_models = json.loads((REPO_ROOT / "config" / "models.json").read_text())
        except (OSError, ValueError):
            cfg_models = {"cloud": [], "local": {}}
        local = cfg_models.get("local", {})
        providers = {"core42": "Core42 (UAE)", "foundry": "Azure AI Foundry (UAE North)"}
        return {
            "cloud": [m["name"] for m in cfg_models.get("cloud", [])],
            "local": local.get("answer"),
            "local_provider": providers.get(local.get("answer_provider", "core42"), "Core42 (UAE)"),
            "cloud_provider": "Azure AI Foundry",
        }


@dataclass(frozen=True)
class Scope:
    """Who a call is for. The classic page is one local user (``user`` None); a service client
    (Open WebUI) names the signed-in user and, for chats, the conversation (ADR-32)."""

    user: str | None = None
    conversation: str | None = None  # the gateway conversation id ("<user>-<chat>" for a user)

    @property
    def folder(self) -> str | None:
        """The user's workspace folder (``users/<id>``), or None for the classic page."""
        return user_folder(self.user) if self.user else None


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else ""


def _scope(request: Request, cfg: PortalSettings, user, conversation, *, need_conversation: bool = False) -> Scope:
    """Validate who a call is for. Naming a user needs the service key: without it anyone on this
    machine could read another user's receipts, thinking or files by naming them."""
    if conversation is not None and not (isinstance(conversation, str) and CONVERSATION_ID_RE.match(conversation)):
        raise HTTPException(422, "conversation must be 1-64 letters, digits or hyphens")
    if need_conversation and conversation is None:
        # Receipts and thinking are read per chat, never for the whole runtime: the runtime's
        # session holds every chat, and thinking holds restored values (real ones).
        raise HTTPException(422, "name the conversation")
    if user is None:
        return Scope(None, conversation)
    if not cfg.service_key or not same_key(_bearer(request), cfg.service_key):
        raise HTTPException(401, "a service key is required to act for a user")
    if not (isinstance(user, str) and USER_ID_RE.match(user)):
        raise HTTPException(422, "user must be 6-32 lowercase letters or digits")
    if conversation is None:
        return Scope(user, None)
    if len(conversation) > MAX_SCOPED_CONVERSATION:
        raise HTTPException(422, f"conversation must be at most {MAX_SCOPED_CONVERSATION} characters for a user")
    return Scope(user, f"{user}-{conversation}")


def service_proof(key: str, nonce: str) -> str:
    """HMAC-SHA256 of the nonce under the service key: what the pipe checks before trusting the portal."""
    return hmac.new(key.encode(), f"{SERVICE_NAME}:{nonce}".encode(), hashlib.sha256).hexdigest()


def _gateway_session(cfg: PortalSettings, scope: Scope) -> str:
    """The gateway session to read: one conversation's, or (classic page) the whole runtime's."""
    return conversation_session(cfg.session, [], scope.conversation) if scope.conversation else cfg.session


async def _from_gateway(http: httpx.AsyncClient, cfg: PortalSettings, path: str, since: float, scope: Scope) -> dict:
    """GET one of the gateway's per-session views, with the gateway key the browser never sees."""
    try:
        r = await http.get(
            f"{cfg.gateway_url}/admin/sessions/{_gateway_session(cfg, scope)}/{path}",
            params={"since": since},
            headers={"Authorization": f"Bearer {cfg.gateway_key}"},
            timeout=10,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"gateway unreachable: {type(exc).__name__}") from exc
    if r.status_code != 200:
        raise HTTPException(502, f"gateway returned HTTP {r.status_code}")
    return r.json()


def _gateway_routes(app: FastAPI, cfg: PortalSettings, http: httpx.AsyncClient) -> None:
    @app.get("/api/receipts")
    async def receipts(request: Request, since: float = 0.0, conversation: str | None = None, user: str | None = None):
        scope = _scope(request, cfg, user, conversation, need_conversation=True)
        return JSONResponse(await _from_gateway(http, cfg, "requests", since, scope))

    @app.get("/api/thinking")
    async def thinking(request: Request, since: float = 0.0, conversation: str | None = None, user: str | None = None):
        scope = _scope(request, cfg, user, conversation, need_conversation=True)
        return JSONResponse(
            await _from_gateway(http, cfg, "thinking", since, scope), headers={"Cache-Control": "no-store"}
        )

    _review_route(app, cfg, http)

    @app.post("/api/upload")
    async def upload(request: Request):
        form = await request.form()
        uploads = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
        if len(uploads) > MAX_FILES:
            raise HTTPException(413, f"attach at most {MAX_FILES} files at a time ({len(uploads)} were sent)")
        files = []
        for f in uploads:
            data = await f.read(MAX_UPLOAD + 1)
            if len(data) > MAX_UPLOAD:
                raise HTTPException(413, f"{f.filename}: over the {MAX_UPLOAD // 1_000_000} MB limit")
            files.append(("files", (f.filename or "upload", data, "application/octet-stream")))
        if not files:
            raise HTTPException(400, "no files")
        headers = {"Authorization": f"Bearer {cfg.gateway_key}"}
        if str(form.get("sovereign") or "").lower() in ("1", "true"):
            headers["X-SH-Sovereign"] = "1"  # read on this machine only, like the turn (ADR-33)
        try:
            r = await http.post(f"{cfg.gateway_url}/v1/documents", files=files, headers=headers, timeout=600)
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"document service unreachable: {type(exc).__name__}") from exc
        if r.status_code == 503 and "SH_LOCAL_ONLY_UNAVAILABLE" in r.text:
            raise HTTPException(503, "Sovereign is on, and no model runs on this device to read attachments")
        if r.status_code != 200:
            raise HTTPException(502, f"document service returned HTTP {r.status_code}")
        return JSONResponse(r.json())


async def _json_body(request: Request, *, allow_nan: bool = True) -> Any:
    """The request body as JSON, or a 400 for one that is not: bytes that are not UTF-8, nesting
    too deep for the parser, half of a surrogate pair and, with ``allow_nan`` off (a body whose
    fields are forwarded as they came), NaN. Each was a 500 or a stream cut short (review, 11 Dec)."""
    try:
        return strict_json(await request.body(), allow_nan=allow_nan)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(400, "body is not JSON") from exc


def _review_route(app: FastAPI, cfg: PortalSettings, http: httpx.AsyncClient) -> None:
    @app.post("/api/review")
    async def review(request: Request):
        """Human approval (architecture §F): record an answer as a draft, or the user's verdict on it.

        Body: ``{"user", "conversation", "message", "verdict", "requests"?, "answer_sha256"?}``; the
        gateway keeps only hashes, ids and verdicts, in its hash-chained audit log."""
        body = await _json_body(request, allow_nan=False)  # its fields are forwarded as they came
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be a JSON object")
        scope = _scope(request, cfg, body.get("user"), body.get("conversation"), need_conversation=True)
        forward = {k: body[k] for k in ("message", "verdict", "requests", "answer_sha256") if k in body}
        try:
            r = await http.post(
                f"{cfg.gateway_url}/admin/sessions/{_gateway_session(cfg, scope)}/review",
                json=forward,
                headers={"Authorization": f"Bearer {cfg.gateway_key}"},
                timeout=10,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"gateway unreachable: {type(exc).__name__}") from exc
        if r.status_code in (400, 404):
            raise HTTPException(r.status_code, (r.json().get("error") or {}).get("message", "refused"))
        if r.status_code != 200:
            raise HTTPException(502, f"gateway returned HTTP {r.status_code}")
        return JSONResponse(r.json())


def _system_prompt(body: dict, scope: Scope) -> str:
    """The portal's system prompt for a turn: mode, Sovereign marker, the user's folder, and the
    chat's session and user markers (the gateway removes the markers before classification)."""
    system = CHAT_PROMPT if body.get("mode") == "chat" else AGENT_PROMPT
    if scope.folder:
        system = f"{system} {USER_FOLDER_PROMPT.format(folder=scope.folder)}"
    if body.get("sovereign"):
        system = f"{LOCAL_ONLY_MARKER}\n{system}"
    if scope.user:
        system = f"{USER_MARKER.format(scope.user)}\n{system}"
    if scope.conversation:  # the gateway's session for this chat (ADR-26)
        system = f"{CONVERSATION_MARKER.format(scope.conversation)}\n{system}"
    return system


def _chat_route(app: FastAPI, cfg: PortalSettings, http: httpx.AsyncClient) -> None:
    @app.post("/api/chat")
    async def chat(request: Request):
        body = await _json_body(request)
        messages = _validate(body)
        user = body.get("user")
        scope = _scope(request, cfg, user, body.get("conversation"), need_conversation=user is not None)
        turn = [{"role": "system", "content": _system_prompt(body, scope)}, *messages]
        return StreamingResponse(
            _relay(http, cfg, turn, scope, inline=bool(body.get("inline"))),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )


def _library_root(cfg: PortalSettings, scope: Scope) -> Path:
    root = cfg.workspace.resolve()
    if scope.folder:
        root = (root / scope.folder).resolve()
        root.mkdir(parents=True, exist_ok=True)
    return root


def _listed(rel: Path, scope: Scope) -> bool:
    """Hidden files are never listed; the classic page does not see signed-in users' folders."""
    if any(part.startswith(".") for part in rel.parts):
        return False
    return bool(scope.user) or rel.parts[:1] != ("users",)


def _library_routes(app: FastAPI, cfg: PortalSettings) -> None:
    @app.get("/api/library")
    async def library_list(request: Request, user: str | None = None):
        """Files Hermes created in its workspace (or in the user's folder), newest first."""
        scope = _scope(request, cfg, user, None)
        root = _library_root(cfg, scope)
        items: list[dict] = []
        for path in root.rglob("*"):
            rel = path.relative_to(root)
            if path.is_file() and _listed(rel, scope):
                st = path.stat()
                items.append(
                    {
                        "name": path.name,
                        "path": str(rel),
                        "format": path.suffix.lstrip(".").lower() or "file",
                        "size": st.st_size,
                        "created_at": st.st_mtime,
                        "url": f"/api/library/file?path={rel}",
                    }
                )
        items.sort(key=lambda i: i["created_at"], reverse=True)
        return {"items": items[:500]}

    @app.get("/api/library/file")
    async def library_file(request: Request, path: str, user: str | None = None):
        scope = _scope(request, cfg, user, None)
        root = _library_root(cfg, scope)
        target = (root / path).resolve()
        if root not in target.parents or not target.is_file() or not _listed(target.relative_to(root), scope):
            raise HTTPException(404, "not found")
        return FileResponse(
            target, media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream", filename=target.name
        )


def _event(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


_TOOL_FIELDS = ("tool", "emoji", "label", "toolCallId", "status")


_STOPPED = {
    "SH_TOOL_LIMIT": "The agent reached its tool-call limit for this turn before it answered. Nothing more was "
    "sent outside. Ask again, or narrow the request.",
    "SH_INPUT_TOO_LARGE": "This conversation is now too long for one model call. Start a new chat, or attach less.",
    "SH_LOCAL_ONLY_UNAVAILABLE": "This turn may not go to the cloud lane, and no local model that may answer it "
    "is available. It was not sent to the cloud lane. Try again shortly.",
    "SH_POLICY_BLOCK": "Policy blocks this request. Nothing was sent to the cloud model.",
}


async def _why_empty(
    http: httpx.AsyncClient, cfg: PortalSettings, messages: list[dict], since: float, scope: Scope
) -> str:
    """Explain a turn that ended without text. Hermes's streaming API reports an agent error as an
    ordinary empty answer, so the reason is read from the gateway's receipts for this conversation."""
    sub = conversation_session(cfg.session, messages, scope.conversation)
    try:
        r = await http.get(
            f"{cfg.gateway_url}/admin/sessions/{sub}/requests",
            params={"since": since - 1},
            headers={"Authorization": f"Bearer {cfg.gateway_key}"},
            timeout=10,
        )
        recs = [x for x in r.json().get("requests", []) if x.get("session_id") in (None, sub)]
    except (httpx.HTTPError, ValueError):
        recs = []
    code = next((x.get("error_code") for x in reversed(recs) if x.get("error_code")), None)
    if code:
        return _STOPPED.get(
            code, f"The agent stopped without an answer ({code}). Nothing more was sent to the cloud model."
        )
    return "The agent finished without an answer. Please try again."


async def _hermes_events(http: httpx.AsyncClient, cfg: PortalSettings, messages: list[dict]):
    """The portal events of one Hermes turn: text deltas, tool steps, or an error."""
    body = {"model": "hermes-agent", "stream": True, "messages": messages}
    try:
        async with http.stream(
            "POST",
            f"{cfg.hermes_url}/v1/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {cfg.hermes_key}"},
        ) as r:
            if r.status_code != 200:
                detail = (await r.aread()).decode("utf-8", "replace")[:300]
                yield {"error": f"Hermes returned HTTP {r.status_code}", "detail": detail}
                return
            async for event, data in _hermes_sse(r):
                for out in _translate(event, data):
                    yield out
    except httpx.HTTPError as exc:
        # Said to the user as it is: nothing left, and what to do (scenario test, 2026-12-07).
        yield {
            "error": f"The Hermes agent is not reachable ({type(exc).__name__}). Nothing was sent anywhere; "
            "try again in a moment."
        }


class _ThinkingFeed:
    """Turns the gateway's restored reasoning (full text per model call) into deltas."""

    def __init__(self, http: httpx.AsyncClient, cfg: PortalSettings, scope: Scope, since: float):
        self.http, self.cfg, self.scope, self.since = http, cfg, scope, since
        self.seen: dict[str, int] = {}

    async def poll(self) -> list[dict]:
        """The reasoning that is new since the last poll, as ``{"thinking": …}`` events; none if the gateway
        cannot be asked."""
        try:
            got = (await _from_gateway(self.http, self.cfg, "thinking", self.since, self.scope)).get("thinking", [])
        except HTTPException:
            return []
        out = []
        for item in got:
            rid, text = str(item.get("request_id", "")), str(item.get("text") or "")
            new = text[self.seen.get(rid, 0) :]
            if new or (item.get("done") and rid not in self.seen):
                out.append({"thinking": {"request_id": rid, "delta": new, "done": bool(item.get("done"))}})
            self.seen[rid] = len(text)
        return out

    async def run(self, queue: asyncio.Queue) -> None:
        """Poll until cancelled, putting each new event on ``queue``."""
        while True:
            await asyncio.sleep(THINKING_POLL_S)
            for out in await self.poll():
                await queue.put(out)


WRITE_TOOLS = ("write_file", "patch", "mcp_secure_files_make_file")  # tools that save a file the turn made


def named_by(path: str, labels: list[str]) -> bool:
    """Whether one of the turn's write steps names this file. Hermes labels a write step with its
    path argument (relative, absolute or cut short with "..."); make_file may have added the
    extension."""
    for label in labels:
        label = label.strip()
        stem = label.removesuffix("...").removesuffix("…").strip()
        if not stem:
            continue
        if path.endswith(stem) or stem.endswith(path) or Path(stem).name == Path(path).name:
            return True
        if stem != label and Path(path).name.startswith(Path(stem).name):  # cut short
            return True
        if Path(path).name.startswith(Path(stem).name + "."):
            return True  # make_file added the extension ("report" -> "report.pdf")
    return False


def _new_files(cfg: PortalSettings, scope: Scope, since: float, written: list[str]) -> list[dict]:
    """Files this turn's agent wrote or changed, in the caller's Library.

    Only files a write step of this turn names: in the browser check (2026-12-07) a Chat-mode
    answer listed two CSV files another session's agent had written at the same moment."""
    root = _library_root(cfg, scope)
    out: list[dict] = []
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if path.is_file() and _listed(rel, scope) and path.stat().st_mtime >= since and named_by(str(rel), written):
            out.append({"name": path.name, "path": str(rel), "size": path.stat().st_size})
    return sorted(out, key=lambda f: f["path"])[:20]


async def _turn_extras(
    http: httpx.AsyncClient, cfg: PortalSettings, scope: Scope, feed: _ThinkingFeed, written: list[str]
) -> list[dict]:
    """After the turn (``inline``): the rest of the thinking, the receipts and the files written."""
    out = await feed.poll()
    try:
        recs = (await _from_gateway(http, cfg, "requests", feed.since, scope)).get("requests", [])
    except HTTPException:
        recs = []
    out.append({"receipts": recs})
    files = _new_files(cfg, scope, feed.since + 1, written) if written else []
    if files:
        out.append({"files": files})
    return out


_END = object()


async def _relay(
    http: httpx.AsyncClient, cfg: PortalSettings, messages: list[dict], scope: Scope, *, inline: bool = False
):
    """Stream Hermes's answer as ``{"delta": …}`` events and its tool steps as ``{"tool": …}``
    events (from ``event: hermes.tool.progress``), framed by ``started`` and ``done``. A turn that
    ends with no text and no error gets an ``error`` event that says why.

    ``inline`` (a chat with a conversation id): the restored thinking streams as ``{"thinking":
    …}`` deltas while Hermes works, and the turn ends with ``{"receipts": …}`` and, if the agent
    wrote files, ``{"files": …}``. Closing the stream stops reading from Hermes."""
    started = time.time()
    said = errored = False
    written: list[str] = []  # the paths this turn's write steps name
    yield _event({"started": started})
    queue: asyncio.Queue = asyncio.Queue()

    async def pump() -> None:
        try:
            async for out in _hermes_events(http, cfg, messages):
                await queue.put(out)
        finally:
            await queue.put(_END)

    feed = _ThinkingFeed(http, cfg, scope, started - 1) if inline and scope.conversation else None
    tasks = [asyncio.create_task(pump())]
    if feed is not None:
        tasks.append(asyncio.create_task(feed.run(queue)))
    try:
        while (out := await queue.get()) is not _END:
            errored = errored or "error" in out
            said = said or bool(out.get("delta", "").strip())
            if (step := out.get("tool")) and step.get("tool") in WRITE_TOOLS and step.get("label"):
                written.append(str(step["label"]))
            yield _event(out)
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
    if feed is not None:
        for out in await _turn_extras(http, cfg, scope, feed, written):
            yield _event(out)
    if not said and not errored:
        yield _event({"error": await _why_empty(http, cfg, messages, started, scope)})
    yield _event({"done": True})


async def _hermes_sse(response: httpx.Response):
    """(event name, data) for each data line of Hermes's SSE stream, until ``[DONE]``."""
    event = ""
    async for line in response.aiter_lines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif not line:
            event = ""
        elif line.startswith("data:"):
            data = line[5:].strip()
            if data == "[DONE]" and event != "hermes.tool.progress":
                return
            yield event, data


def _translate(event: str, data: str) -> list[dict]:
    """The portal events for one Hermes SSE data line: a tool step, text deltas, or an error."""
    try:
        payload = json.loads(data)
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, dict):
        return []
    if event == "hermes.tool.progress":
        return [{"tool": {k: payload.get(k) for k in _TOOL_FIELDS}, "ts": time.time()}]
    if "error" in payload:
        err = payload["error"]
        return [{"error": err.get("message") if isinstance(err, dict) else str(err)}]
    return [
        {"delta": text}
        for choice in payload.get("choices") or []
        if (text := (choice.get("delta") or {}).get("content"))
    ]


def main() -> None:  # pragma: no cover - CLI entry point
    """Run the portal with uvicorn on 127.0.0.1:SH_PORTAL_PORT (8080 by default)."""
    import uvicorn

    from ..config import _otel_endpoint
    from ..logship import ship_logs

    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ship_logs(_otel_endpoint(), "portal")  # content-free log records to the collector (ADR-38)
    uvicorn.run(create_portal_app(), host="127.0.0.1", port=int(os.environ.get("SH_PORTAL_PORT", "8080")))


if __name__ == "__main__":  # pragma: no cover
    main()
