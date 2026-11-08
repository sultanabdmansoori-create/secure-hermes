"""sh-portal: a minimal chat portal over the Hermes API server (architecture §B, interfaces I1/I3).

    browser ──I1──> portal (this app) ──I3──> Hermes API server :8642 ──I4──> gateway :8787 ──> cloud

The portal is a thin backend-for-frontend:

* ``POST /api/chat`` relays a conversation to Hermes and streams the answer back as SSE.
* ``GET /api/receipts`` shows the gateway's content-free record for this session (level, lane,
  masked span counts, cost) and the masked text that left, never originals.
* It holds the Hermes and gateway keys; the browser never sees them.

Not built (ADR-16): OIDC login through Keycloak, uploads and review, a per-user Hermes runtime.
Bind it to 127.0.0.1 only.
"""
from __future__ import annotations

import json
import logging
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from ..config import REPO_ROOT

log = logging.getLogger("secure_hermes.portal")
STATIC = Path(__file__).parent / "static"
MAX_MESSAGES = 60
MAX_CHARS = 20_000


@dataclass(frozen=True)
class PortalSettings:
    hermes_url: str
    hermes_key: str = field(repr=False)
    gateway_url: str
    gateway_key: str = field(repr=False)
    session: str  # the gateway session id this portal's Hermes runtime uses (?sh_session=)

    @classmethod
    def from_env(cls) -> "PortalSettings":
        load_dotenv(REPO_ROOT / ".env", override=False)
        missing = [k for k in ("SH_HERMES_API_KEY", "SH_GATEWAY_KEYS", "SH_PORTAL_SESSION") if not os.environ.get(k)]
        if missing:
            raise RuntimeError(f"portal: missing environment variables {missing} (start it with `make up`)")
        return cls(hermes_url=os.environ.get("SH_HERMES_API_URL", "http://127.0.0.1:8642").rstrip("/"),
                   hermes_key=os.environ["SH_HERMES_API_KEY"],
                   gateway_url=os.environ.get("SH_GATEWAY_URL", "http://127.0.0.1:8787").rstrip("/"),
                   gateway_key=os.environ["SH_GATEWAY_KEYS"].split(",")[0].strip(),
                   session=os.environ["SH_PORTAL_SESSION"])


def _validate(body) -> list[dict]:
    """Only user/assistant text turns from the browser; Hermes owns system prompts and tools."""
    messages = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(messages, list) or not messages or len(messages) > MAX_MESSAGES:
        raise HTTPException(422, f"messages must be a list of 1-{MAX_MESSAGES} turns")
    clean = []
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant") or not isinstance(m.get("content"), str):
            raise HTTPException(422, "each message needs role user|assistant and string content")
        if len(m["content"]) > MAX_CHARS:
            raise HTTPException(413, f"a message is longer than {MAX_CHARS} characters")
        clean.append({"role": m["role"], "content": m["content"]})
    if clean[-1]["role"] != "user":
        raise HTTPException(422, "the last message must be from the user")
    return clean


def create_portal_app(settings: PortalSettings | None = None, client: httpx.AsyncClient | None = None) -> FastAPI:
    cfg = settings or PortalSettings.from_env()
    http = client or httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=5.0))

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if client is None:
            await http.aclose()

    app = FastAPI(title="Secure Hermes portal", version="0.1.0", docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    async def health():
        out = {"session": cfg.session, "gateway": None, "hermes": False}
        try:
            r = await http.get(f"{cfg.gateway_url}/readyz", timeout=10)
            out["gateway"] = r.json()
        except (httpx.HTTPError, ValueError):
            out["gateway"] = {"ready": False}
        try:
            r = await http.get(f"{cfg.hermes_url}/health", timeout=5)
            out["hermes"] = r.status_code == 200
        except httpx.HTTPError:
            pass
        return out

    @app.get("/api/receipts")
    async def receipts(since: float = 0.0):
        try:
            r = await http.get(f"{cfg.gateway_url}/admin/sessions/{cfg.session}/requests", params={"since": since},
                               headers={"Authorization": f"Bearer {cfg.gateway_key}"}, timeout=10)
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"gateway unreachable: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise HTTPException(502, f"gateway returned HTTP {r.status_code}")
        return JSONResponse(r.json())

    @app.post("/api/chat")
    async def chat(request: Request):
        try:
            body = await request.json()
        except json.JSONDecodeError as exc:
            raise HTTPException(400, "body is not JSON") from exc
        messages = _validate(body)
        return StreamingResponse(_relay(http, cfg, messages), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store"})

    return app


def _event(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _relay(http: httpx.AsyncClient, cfg: PortalSettings, messages: list[dict]):
    """Stream Hermes's answer as ``{"delta": …}`` events, framed by ``started`` and ``done``."""
    yield _event({"started": time.time()})
    body = {"model": "hermes-agent", "stream": True, "messages": messages}
    try:
        async with http.stream("POST", f"{cfg.hermes_url}/v1/chat/completions", json=body,
                               headers={"Authorization": f"Bearer {cfg.hermes_key}"}) as r:
            if r.status_code != 200:
                detail = (await r.aread()).decode("utf-8", "replace")[:300]
                yield _event({"error": f"Hermes returned HTTP {r.status_code}", "detail": detail})
                return
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if "error" in chunk:
                    err = chunk["error"]
                    yield _event({"error": err.get("message") if isinstance(err, dict) else str(err)})
                    continue
                for choice in chunk.get("choices") or []:
                    text = (choice.get("delta") or {}).get("content")
                    if text:
                        yield _event({"delta": text})
    except httpx.HTTPError as exc:
        yield _event({"error": f"Hermes unreachable: {type(exc).__name__}"})
        return
    yield _event({"done": True})


def main() -> None:  # pragma: no cover - CLI entry point
    import uvicorn

    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(create_portal_app(), host="127.0.0.1", port=int(os.environ.get("SH_PORTAL_PORT", "8080")))


if __name__ == "__main__":  # pragma: no cover
    main()
