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
* ``GET  /api/library``   lists the files Hermes wrote with its own file tools in its workspace
                          (``var/workspace``), for download: the Library. Hermes produces the outputs;
                          the portal only shows them.

Not built: OIDC login (bound to 127.0.0.1), per-user Hermes runtimes, server-side chat history
(chats live in the browser's local storage on this machine; "Temporary" chats are not kept).
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from .. import __version__
from ..attachments.extract import Limits
from ..config import REPO_ROOT
from ..sessions import CONVERSATION_ID_RE, CONVERSATION_MARKER, conversation_session

log = logging.getLogger("secure_hermes.portal")
STATIC = Path(__file__).parent / "static"
_ASSETS = {"portal.css": "text/css; charset=utf-8", "portal.js": "text/javascript; charset=utf-8"}
MAX_MESSAGES = 60
MAX_CHARS = 150_000
MAX_UPLOAD = Limits().max_bytes  # the document service's own limits, checked here before relaying
MAX_FILES = Limits().max_files

# "table" used to be in the list of things to save as a file: in the portal on 2026-11-09, "put the
# comparison in a table" became a CSV that the model rewrote until the tool limit (ADR-23).
AGENT_PROMPT = (
    "You are working inside Secure Hermes for a government entity. Values written as [TYPE_n] are "
    "withheld locally and restored for the user; keep them exactly as written. Use your tools when the "
    "user refers to local files. Answer in the chat by default: this portal renders Markdown, so show "
    "tables as Markdown tables. Only when the user asks for a file to keep (for example 'save', "
    "'export', 'as a CSV / Word / Markdown file'), write it once with write_file using just a file name "
    "such as award-brief.md (no folders), then say its name and show the key content; change a file "
    "again only when the user asks. Answer in the user's language."
)
CHAT_PROMPT = (
    "You are working inside Secure Hermes. Answer directly and concisely in the user's language, without "
    "using tools. Values written as [TYPE_n] are withheld locally; keep them exactly as written."
)
LOCAL_ONLY_MARKER = "[[SH-LOCAL-ONLY]]"


@dataclass(frozen=True)
class PortalSettings:
    """Where the portal finds Hermes and the gateway, and the keys it uses for them (never sent to the browser)."""

    hermes_url: str
    hermes_key: str = field(repr=False)
    gateway_url: str
    gateway_key: str = field(repr=False)
    session: str  # the runtime-level gateway session id Hermes uses (?sh_session=)
    workspace: Path = REPO_ROOT / "var" / "workspace"  # Hermes TERMINAL_CWD: where its file tools write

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

    app = FastAPI(title="Secure Hermes portal", version=__version__, docs_url=None, redoc_url=None, lifespan=lifespan)
    _guard_routes(app)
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


def _guard_routes(app: FastAPI) -> None:
    """Security headers on every response, and a same-origin check on every state-changing call.

    There is no login (the portal binds to 127.0.0.1), so another site open in the same browser
    could otherwise post a chat or an upload to it (CSRF; the architecture's I1 asks for CSRF
    protection). A browser always sends ``Origin`` on a cross-origin POST; it must name this host.
    """

    @app.middleware("http")
    async def guard(request: Request, call_next):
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

    @app.get("/api/models")
    async def models():
        """What answers: the cloud route (masked text only) and the local lane (sovereign)."""
        try:
            cfg_models = json.loads((REPO_ROOT / "config" / "models.json").read_text())
        except (OSError, ValueError):
            cfg_models = {"cloud": [], "local": {}}
        return {
            "cloud": [m["name"] for m in cfg_models.get("cloud", [])],
            "local": cfg_models.get("local", {}).get("answer"),
            "local_provider": "Core42 (UAE)",
            "cloud_provider": "Azure AI Foundry",
        }


async def _from_gateway(http: httpx.AsyncClient, cfg: PortalSettings, path: str, since: float) -> dict:
    """GET one of the gateway's per-session views, with the gateway key the browser never sees."""
    try:
        r = await http.get(
            f"{cfg.gateway_url}/admin/sessions/{cfg.session}/{path}",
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
    async def receipts(since: float = 0.0):
        return JSONResponse(await _from_gateway(http, cfg, "requests", since))

    @app.get("/api/thinking")
    async def thinking(since: float = 0.0):
        return JSONResponse(await _from_gateway(http, cfg, "thinking", since), headers={"Cache-Control": "no-store"})

    @app.post("/api/upload")
    async def upload(request: Request):
        form = await request.form()
        uploads = [f for f in form.getlist("files") if hasattr(f, "read")]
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
        try:
            r = await http.post(
                f"{cfg.gateway_url}/v1/documents",
                files=files,
                headers={"Authorization": f"Bearer {cfg.gateway_key}"},
                timeout=600,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"document service unreachable: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise HTTPException(502, f"document service returned HTTP {r.status_code}")
        return JSONResponse(r.json())


def _system_prompt(body: dict, conversation: str | None) -> str:
    """The portal's system prompt for a turn: mode, Sovereign marker, and the chat's session marker."""
    system = CHAT_PROMPT if body.get("mode") == "chat" else AGENT_PROMPT
    if body.get("sovereign"):
        system = f"{LOCAL_ONLY_MARKER}\n{system}"
    if conversation:  # the gateway's session for this chat (ADR-26); removed before classification
        system = f"{CONVERSATION_MARKER.format(conversation)}\n{system}"
    return system


def _chat_route(app: FastAPI, cfg: PortalSettings, http: httpx.AsyncClient) -> None:
    @app.post("/api/chat")
    async def chat(request: Request):
        try:
            body = await request.json()
        except json.JSONDecodeError as exc:
            raise HTTPException(400, "body is not JSON") from exc
        messages = _validate(body)
        conversation = body.get("conversation")
        if conversation is not None and not (isinstance(conversation, str) and CONVERSATION_ID_RE.match(conversation)):
            raise HTTPException(422, "conversation must be 1-64 letters, digits or hyphens")
        turn = [{"role": "system", "content": _system_prompt(body, conversation)}, *messages]
        return StreamingResponse(
            _relay(http, cfg, turn, conversation), media_type="text/event-stream", headers={"Cache-Control": "no-store"}
        )


def _library_routes(app: FastAPI, cfg: PortalSettings) -> None:
    @app.get("/api/library")
    async def library_list():
        """Files Hermes created in its workspace, newest first (hidden files are never listed)."""
        root = cfg.workspace.resolve()
        items = []
        for path in root.rglob("*"):
            rel = path.relative_to(root)
            if path.is_file() and not any(part.startswith(".") for part in rel.parts):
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
    async def library_file(path: str):
        root = cfg.workspace.resolve()
        target = (root / path).resolve()
        if (
            root not in target.parents
            or not target.is_file()
            or any(p.startswith(".") for p in target.relative_to(root).parts)
        ):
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
    "SH_LOCAL_ONLY_UNAVAILABLE": "This turn has to be answered locally, but the local model is unavailable. Nothing "
    "was sent outside. Try again shortly.",
    "SH_POLICY_BLOCK": "Policy blocks this request. Nothing was sent outside.",
}


async def _why_empty(
    http: httpx.AsyncClient, cfg: PortalSettings, messages: list[dict], since: float, conversation: str | None = None
) -> str:
    """Explain a turn that ended without text. Hermes's streaming API reports an agent error as an
    ordinary empty answer, so the reason is read from the gateway's receipts for this conversation."""
    sub = conversation_session(cfg.session, messages, conversation)
    try:
        r = await http.get(
            f"{cfg.gateway_url}/admin/sessions/{cfg.session}/requests",
            params={"since": since - 1},
            headers={"Authorization": f"Bearer {cfg.gateway_key}"},
            timeout=10,
        )
        recs = [x for x in r.json().get("requests", []) if x.get("session_id") in (None, sub)]
    except (httpx.HTTPError, ValueError):
        recs = []
    code = next((x.get("error_code") for x in reversed(recs) if x.get("error_code")), None)
    if code:
        return _STOPPED.get(code, f"The agent stopped without an answer ({code}). Nothing more was sent outside.")
    return "The agent finished without an answer. Please try again."


async def _relay(http: httpx.AsyncClient, cfg: PortalSettings, messages: list[dict], conversation: str | None = None):
    """Stream Hermes's answer as ``{"delta": …}`` events and its tool steps as ``{"tool": …}``
    events (from ``event: hermes.tool.progress``), framed by ``started`` and ``done``. A turn that
    ends with no text and no error gets an ``error`` event that says why."""
    started = time.time()
    said = errored = False
    yield _event({"started": started})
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
                yield _event({"error": f"Hermes returned HTTP {r.status_code}", "detail": detail})
                return
            async for event, data in _hermes_sse(r):
                for out in _translate(event, data):
                    errored = errored or "error" in out
                    said = said or bool(out.get("delta", "").strip())
                    yield _event(out)
    except httpx.HTTPError as exc:
        yield _event({"error": f"Hermes unreachable: {type(exc).__name__}"})
        return
    if not said and not errored:
        yield _event({"error": await _why_empty(http, cfg, messages, started, conversation)})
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

    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(create_portal_app(), host="127.0.0.1", port=int(os.environ.get("SH_PORTAL_PORT", "8080")))


if __name__ == "__main__":  # pragma: no cover
    main()
