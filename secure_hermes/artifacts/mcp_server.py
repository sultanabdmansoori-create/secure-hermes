"""MCP server that lets Hermes make files of every common type, on this machine (ADR-35).

Hermes launches it over stdio and sees one tool, ``mcp_secure_files_make_file``. The model sends
a document spec (or names a Markdown/CSV file it wrote) with placeholders; the gateway restores
the real values in the tool's arguments before Hermes runs it, exactly as for ``write_file``, and
this process renders the file into the agent's workspace. Nothing it renders is sent anywhere:
the reply to the model is one line (name, type, size), and the file reaches the user through the
portal's Library or Open WebUI.

Paths: relative to the workspace (``TERMINAL_CWD``, else this project's ``var/workspace``), with
no ``..``, no hidden folder, no link out of the workspace. For a signed-in user the gateway also
requires the path to be inside ``users/<id>/`` (ADR-32).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from ..config import REPO_ROOT
from .render import ALIASES, FORMATS, render, warm
from .spec import SpecError, from_any

log = logging.getLogger(__name__)
MAX_SOURCE_BYTES = 2_000_000
SOURCE_KINDS = {".md": "md", ".markdown": "md", ".txt": "md", ".csv": "csv", ".json": "json"}


def workspace() -> Path:
    """The agent's workspace: the folder Hermes's file tools resolve relative paths against."""
    raw = os.environ.get("TERMINAL_CWD", "")
    root = Path(raw).expanduser() if raw and not raw.startswith("${") else REPO_ROOT / "var" / "workspace"
    return root.resolve()


def safe_path(path: str, root: Path) -> Path:
    """The file inside ``root`` that a relative ``path`` names, else SpecError."""
    text = str(path or "").strip()
    parts = [p for p in re.split(r"[\\/]+", text) if p not in ("", ".")]
    if not parts or text.startswith(("/", "~", "\\")) or re.match(r"^[A-Za-z]:", text):
        raise SpecError(f"'{path}': give a relative path inside your folder, such as users/<id>/report.pdf")
    if ".." in parts or any(p.startswith(".") for p in parts):
        raise SpecError(f"'{path}': no '..' and no hidden folders")
    real = (root / Path(*parts)).resolve()
    if root != real and root not in real.parents:
        raise SpecError(f"'{path}' leads outside the workspace")
    return real


def make(path: str, fmt: str = "", spec: Any = None, source: str = "", root: Path | None = None) -> str:
    """Render and save one file; the reply the model sees."""
    root = root or workspace()
    target = safe_path(path, root)
    ext = target.suffix.lower().lstrip(".")
    want = ALIASES.get(fmt.lower().lstrip("."), fmt.lower().lstrip(".")) if fmt else ""
    if not want:
        want = ALIASES.get(ext, ext)
    if want not in FORMATS:
        raise SpecError(f"say which format: one of {', '.join(FORMATS)} (from the file name or 'format')")
    if ALIASES.get(ext, ext) != want:
        if ext in FORMATS or ext in ALIASES:  # the portal attaches the file its path names: never rename
            raise SpecError(f"'{path}' ends in .{ext} but the format is {want}; name the file .{want}")
        target = target.with_name(f"{target.name}.{want}")  # "report" -> "report.pdf"
    source_text, kind = None, ""
    if source:
        src = safe_path(source, root)
        kind = SOURCE_KINDS.get(src.suffix.lower(), "")
        if not kind:
            raise SpecError(f"'{source}': a source must be Markdown, text, CSV or JSON")
        if not src.is_file():
            raise SpecError(f"'{source}' does not exist; write it first, or give 'spec'")
        if src.stat().st_size > MAX_SOURCE_BYTES:
            raise SpecError(f"'{source}' is larger than 2 MB")
        source_text = src.read_text(encoding="utf-8", errors="replace")
    doc = from_any(spec, source_text, kind)
    out = render(want, doc)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.part")
    tmp.write_bytes(out.data)
    tmp.replace(target)
    rel = target.relative_to(root).as_posix()
    notes = "".join(f" Note: {w}." for w in out.warnings)
    return f"Saved {rel} ({want.upper()}, {out.summary}, {len(out.data):,} bytes).{notes}"


def build_server() -> MCPServer:
    """The MCP server with its one tool."""
    server = MCPServer(
        name="secure-files",
        instructions=(
            "Make files on this machine: Word, PDF, Excel, PowerPoint, HTML, CSV, Markdown, JSON or text. "
            "Use make_file; there is no terminal or code execution."
        ),
    )

    @server.tool(
        description=(
            "Create a file in your folder: .docx (Word), .pdf, .xlsx (Excel, with formulas), .pptx (PowerPoint), "
            ".html (a styled web page), .csv, .md, .json or .txt. 'path' is the file to write, relative, in your "
            "folder. Give the content as 'spec': an object with 'title', optional 'subtitle' and 'theme' (e.g. "
            "ocean-depths, modern-minimalist), and one of: 'markdown' (headings, paragraphs, - bullets, 1. lists, "
            "| tables |, > quotes, --- for a page or slide break); 'blocks' (list of {type: heading|paragraph|"
            "bullets|numbered|table|quote|code|page_break, text, level, items, columns, rows}); 'slides' (list of "
            "{title, subtitle, bullets, table: {columns, rows}, notes, layout: title|section|content}); or 'sheets' "
            "(list of {name, columns, rows, number_formats}; a cell starting with '=' is a formula, e.g. "
            "'=SUM(B2:B9)'). Or give 'source': a .md, .csv or .json file in your folder to convert. Any format "
            "can be made from any of these: Markdown becomes slides by heading, tables become sheets."
        )
    )
    async def make_file(path: str, format: str = "", spec: dict | str | None = None, source: str = "") -> str:
        try:
            return await asyncio.to_thread(make, path, format, spec, source)
        except SpecError as exc:
            return f"Error: {exc}. Nothing was written."
        except Exception as exc:
            log.exception("make_file failed")
            return f"Error: the file could not be made ({type(exc).__name__}). Nothing was written."

    return server


def main() -> None:  # pragma: no cover - launched by Hermes over stdio
    """Run the MCP server over stdio."""
    logging.basicConfig(level="WARNING")
    threading.Thread(target=warm, name="soffice-warm-up", daemon=True).start()
    build_server().run("stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
