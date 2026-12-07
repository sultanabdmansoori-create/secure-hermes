"""MCP server that lets any Hermes front end read any local file through Secure Hermes.

Hermes (CLI, dashboard, Desktop app) launches this over stdio and sees two tools:
``mcp_secure_docs_read_document`` and ``mcp_secure_docs_list_documents``. Reading happens on this
machine (parsers, LibreOffice, local vision, local Whisper). The returned text goes back to Hermes
and, on Hermes's next model call, through the gateway's masking like any other tool result. This
replaces giving the agent a terminal, which could send restored values over the network (§K).

Only files under the allowed roots are readable: this project's ``var/uploads`` and
``var/workspace`` by default, or the folders in ``SH_DOC_ROOTS`` (colon-separated), e.g.
``SH_DOC_ROOTS=~/Desktop:~/Documents``. The default stays inside the project because, in this
build, what the reader extracts reaches Core42, the stand-in for the on-prem local model (ADR-6),
in plaintext. Hidden files and folders (``.ssh``, ``.env``, …) and Secure Hermes's own files are
always refused.

The reader only checks paths and reads bytes. The file itself goes to the gateway's document
service (``POST /v1/documents``, interface I2) with this runtime's gateway key (``SH_GATEWAY_KEY``,
which Hermes already holds), so this process holds no provider key and makes no model call of its
own: image reading and transcription run in the gateway, under its audit (ADR-29). Until the
2026-11-12 review it built its own document service from the whole ``.env``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
from dotenv import dotenv_values
from mcp.server import MCPServer

from ..config import REPO_ROOT
from .service import DocumentService, render
from .types import KIND_LABELS, AttachmentError, sniff

log = logging.getLogger(__name__)


def _setting(name: str) -> str:
    """A setting from the environment Hermes gives this process (its ``env`` block in the Hermes
    config; Hermes passes nothing else), else from this project's ``.env``, read for that one
    name only: provider keys there are never loaded. An unexpanded ``${VAR}`` counts as unset."""
    value = os.environ.get(name, "")
    if not value or value.startswith("${"):
        value = dotenv_values(REPO_ROOT / ".env").get(name) or ""
    return "" if value.startswith("${") else value


def allowed_roots() -> list[Path]:
    """The folders files may be read from, resolved; folders that do not exist are left out.

    ``SH_DOC_ROOTS`` (colon-separated) when set, else this project's ``var/uploads`` and ``var/workspace``.
    """
    raw = _setting("SH_DOC_ROOTS")
    if raw:
        roots = [Path(p).expanduser() for p in raw.split(":") if p.strip()]
    else:
        roots = [REPO_ROOT / "var" / "uploads", REPO_ROOT / "var" / "workspace"]
    return [r.resolve() for r in roots if r.exists()]


def _shown(root: Path) -> str:
    """A root as the model and the user may see it: relative to this project, else its name only.
    The absolute path names the server's home folder, so its account (found by the files-in/out
    runner, 2026-12-08: the refusal went to the model and into the answer)."""
    own = REPO_ROOT.resolve()
    if root == own or own in root.parents:
        return root.relative_to(own).as_posix()
    return root.name or "/"


def check_path(path: str, roots: list[Path]) -> Path:
    """Resolve symlinks, then require the path to sit under an allowed root and not be hidden."""
    p = Path(path).expanduser()
    if not p.is_absolute():
        # Relative to the agent's workspace, where Hermes's own file tools work (TERMINAL_CWD). It
        # used to be the first root (~/Desktop): "inbox/award.docx" was not found (e2e, 2026-11-09).
        base = Path(_setting("TERMINAL_CWD") or REPO_ROOT / "var" / "workspace")
        p = (base if base.exists() else roots[0] if roots else Path.cwd()) / p
    real = p.resolve()
    if not any(real == r or r in real.parents for r in roots):
        raise AttachmentError(
            403,
            "SH_DOC_PATH_REFUSED",
            f"{path}: outside the folders Secure Hermes may read ({', '.join(_shown(r) for r in roots)})",
        )
    if any(part.startswith(".") for part in real.parts[1:]):
        raise AttachmentError(403, "SH_DOC_PATH_REFUSED", f"{path}: hidden files and folders are never read")
    own = REPO_ROOT.resolve()
    shared = [(own / "var" / "uploads").resolve(), (own / "var" / "workspace").resolve()]
    if (real == own or own in real.parents) and not any(real == d or d in real.parents for d in shared):
        # Secure Hermes's own code, config and state: the audit DB, and Hermes's session store with
        # every past conversation in clear. The repository sits under ~/Desktop, an allowed root, so
        # the agent could read them (e2e artifacts check, 2026-11-09).
        raise AttachmentError(403, "SH_DOC_PATH_REFUSED", f"{path}: Secure Hermes's own files are never read")
    return real


# (file name, bytes) -> the rendered, labelled text of the file, or an "Error (...)" line
Reader = Callable[[str, bytes], Awaitable[str]]


class GatewayReader:
    """Reads a file through the gateway's document service with this runtime's gateway key."""

    def __init__(
        self,
        base_url: str | None = None,
        key: str | None = None,
        *,
        http: httpx.AsyncClient | None = None,
        timeout_s: float = 300.0,
    ):
        self.base_url = (base_url or _setting("SH_GATEWAY_URL") or "http://127.0.0.1:8787").rstrip("/")
        self._key = key if key is not None else _setting("SH_GATEWAY_KEY")
        self._http = http
        self._timeout = timeout_s

    async def __call__(self, name: str, data: bytes) -> str:
        """Send one file to the gateway's ``/v1/documents`` and return its rendered text and warnings.

        A missing key, an unreachable gateway or a refused file comes back as an ``Error (CODE): ...``
        line for the agent to read, not as an exception.
        """
        if not self._key:
            return "Error (SH_NO_GATEWAY_KEY): the document reader needs SH_GATEWAY_KEY (Hermes sets it)."
        files = [("files", (name, data, "application/octet-stream"))]
        auth = {"Authorization": f"Bearer {self._key}"}
        try:
            if self._http is not None:
                r = await self._http.post(f"{self.base_url}/v1/documents", files=files, headers=auth)
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as http:
                    r = await http.post(f"{self.base_url}/v1/documents", files=files, headers=auth)
        except httpx.HTTPError as exc:
            return f"Error (SH_GATEWAY_UNREACHABLE): the Secure Hermes gateway did not answer ({type(exc).__name__})."
        if r.status_code != 200:
            try:
                err = r.json()["error"]
                return f"Error ({err['code']}): {err['message']}"
            except (ValueError, KeyError, TypeError):
                return f"Error (HTTP {r.status_code}): the gateway refused the file."
        doc = r.json()["documents"][0]
        if doc.get("error"):
            return f"Error ({doc['error']['code']}): {doc['error']['message']}"
        return doc["text"] + "".join(f"\n[note] {w}" for w in doc.get("warnings") or [])


def in_process_reader(service: DocumentService) -> Reader:
    """A reader that runs a document service in this process (tests, or a deployment without the
    gateway's HTTP interface)."""

    async def read(name: str, data: bytes) -> str:
        try:
            att = await service.ingest(name, data)
        except AttachmentError as exc:
            return f"Error ({exc.code}): {exc.message}"
        return render(att) + "".join(f"\n[note] {w}" for w in att.warnings)

    return read


def build_server(read: Reader | None = None) -> MCPServer:
    """The MCP server with its two tools; files are read by ``read`` (default: the gateway)."""
    roots = allowed_roots()
    reader = read or GatewayReader()

    server = MCPServer(
        name="secure-docs",
        instructions=(
            "Read local files of any common type through Secure Hermes. Use read_document for documents, "
            "spreadsheets, databases, e-mails, web pages, archives, images, scans, audio and video."
        ),
    )

    @server.tool(
        description=(
            "Read a local file and return its full text, inside the organisation. Supports PDF (including scans), "
            "Word (.docx/.doc), Excel (.xlsx/.xls), PowerPoint (.pptx/.ppt), OpenDocument, RTF, EPUB, e-mail "
            "(.eml/.msg) with attachments, HTML, XML, JSON, CSV, Markdown, code and text, SQLite databases, Parquet, "
            "ZIP/TAR archives, images and photos (text is transcribed and the image described), audio and video "
            "(transcribed). Returns the sensitivity label when the document has one."
        )
    )
    async def read_document(path: str) -> str:
        try:
            real = check_path(path, roots)
        except AttachmentError as exc:
            return f"Error ({exc.code}): {exc.message}"
        if not real.is_file():
            return f"Error: {path} is not a file."
        return await reader(real.name, await asyncio.to_thread(real.read_bytes))

    @server.tool(description="List files in a local folder (name, type, size) so you can choose one to read.")
    async def list_documents(directory: str) -> str:
        try:
            real = check_path(directory, roots)
        except AttachmentError as exc:
            return f"Error ({exc.code}): {exc.message}"
        if not real.is_dir():
            return f"Error: {directory} is not a folder."
        lines = []
        for entry in sorted(real.iterdir())[:200]:
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                lines.append(f"[folder] {entry.name}/")
                continue
            try:
                with entry.open("rb") as f:
                    kind = sniff(entry.name, f.read(65536))
                label = KIND_LABELS.get(kind, kind)
            except AttachmentError:
                label = "not supported"
            lines.append(f"{entry.name}\t{label}\t{entry.stat().st_size:,} bytes")
        return "\n".join(lines) or "(empty folder)"

    return server


def main() -> None:  # pragma: no cover - launched by Hermes over stdio
    """Run the MCP server over stdio."""
    logging.basicConfig(level="WARNING")
    build_server().run("stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
