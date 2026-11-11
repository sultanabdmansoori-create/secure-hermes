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
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from mcp.server import MCPServer

from ..config import REPO_ROOT, load_settings
from ..policy import Policy
from .convert import Transcriber
from .service import DocumentService, render
from .types import KIND_LABELS, AttachmentError, sniff
from .vision import ImageReader

log = logging.getLogger(__name__)


def allowed_roots() -> list[Path]:
    raw = os.environ.get("SH_DOC_ROOTS")
    if raw:
        roots = [Path(p).expanduser() for p in raw.split(":") if p.strip()]
    else:
        roots = [REPO_ROOT / "var" / "uploads", REPO_ROOT / "var" / "workspace"]
    return [r.resolve() for r in roots if r.exists()]


def check_path(path: str, roots: list[Path]) -> Path:
    """Resolve symlinks, then require the path to sit under an allowed root and not be hidden."""
    p = Path(path).expanduser()
    if not p.is_absolute():
        # Relative to the agent's workspace, where Hermes's own file tools work (TERMINAL_CWD). It
        # used to be the first root (~/Desktop): "inbox/award.docx" was not found (e2e, 2026-11-09).
        base = Path(os.environ.get("TERMINAL_CWD") or REPO_ROOT / "var" / "workspace")
        p = (base if base.exists() else roots[0] if roots else Path.cwd()) / p
    real = p.resolve()
    if not any(real == r or r in real.parents for r in roots):
        raise AttachmentError(
            403,
            "SH_DOC_PATH_REFUSED",
            f"{path}: outside the folders Secure Hermes may read ({', '.join(map(str, roots))})",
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


def build_server(service: DocumentService | None = None) -> MCPServer:
    roots = allowed_roots()
    holder: dict = {"service": service}

    def svc() -> DocumentService:
        if holder["service"] is None:
            settings = load_settings()
            policy = Policy(settings.policy_path)
            reader = ImageReader(settings.local, settings.local_vision_deployment)
            holder["service"] = DocumentService(policy, reader, Transcriber(settings.transcription_model))
        return holder["service"]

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
            if not real.is_file():
                return f"Error: {path} is not a file."
            data = await asyncio.to_thread(real.read_bytes)
            att = await svc().ingest(real.name, data)
        except AttachmentError as exc:
            return f"Error ({exc.code}): {exc.message}"
        notes = "".join(f"\n[note] {w}" for w in att.warnings)
        return render(att) + notes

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
    logging.basicConfig(level="WARNING")
    build_server().run("stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
