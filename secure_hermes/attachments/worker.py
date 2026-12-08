"""The isolated parse worker: one process per document, no network, no keys, results as JSON.

``isolation.IsolatedParser`` starts it ahead of time (a warm spare) as
``python -I -B -c BOOT <package root> [options]`` inside ``sandbox-exec`` on macOS or ``unshare``
on Linux, with a scrubbed environment and its own temporary folder as HOME and TMPDIR. It sets
its resource limits, imports the parsers, then waits for one job on stdin, writes one JSON result
and exits. Nothing it does can reach the gateway's keys: it never had them.

Job, on stdin: one JSON header line, then ``size`` raw bytes::

    {"op": "parse", "name": "memo.docx", "size": n, "limits": {...}, "transcription_model": "small"}
    {"op": "ocr", "size": n, "langs": "eng+ara"}
    {"op": "selfcheck", "size": 0, "connect": ["127.0.0.1", 4242], "write": "/path", "read": "/path"}

Result, on the original stdout (fd 1 is pointed at stderr, so a library that prints cannot corrupt
it): ``{"ok": true, "parsed": {...}}``, ``{"ok": true, "text": "..."}`` or
``{"ok": false, "error": {"status", "code", "message"}}``.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time

# The parsers and their libraries, imported before the job arrives so a warm spare answers at once.
_PRELOAD = (
    "PIL.Image",
    "PIL.PngImagePlugin",
    "pypdf",
    "pypdfium2",
    "docx",
    "pptx",
    "openpyxl",
    "defusedxml",
    "secure_hermes.attachments.parse",  # and with it the extractors, converters and image decoding
)
_MAX_HEADER = 64 * 1024


def main(argv: list[str]) -> None:
    """Run one job. ``argv``: ``--cpu S``, ``--memory-mb N``, ``--file-mb N`` and ``--chaos``."""
    opts = _options(argv)
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # stray prints (ours, libraries', child programs') go to stderr, not the result
    _limit_resources(opts)
    for name in _PRELOAD:
        try:
            __import__(name)
        except Exception:  # noqa: BLE001 - an optional library; the job will say what is missing
            pass
    from .types import AttachmentError

    header_line = sys.stdin.buffer.readline(_MAX_HEADER)
    if not header_line.strip():
        os._exit(0)  # the parent closed a spare it no longer needs
    header = json.loads(header_line)
    data = sys.stdin.buffer.read(int(header.get("size", 0)))
    try:
        if opts.get("chaos") and header.get("chaos"):
            _chaos(header["chaos"])
        result = _run(header, data)
    except AttachmentError as exc:
        result = {"ok": False, "error": {"status": exc.status, "code": exc.code, "message": exc.message}}
    except Exception as exc:  # noqa: BLE001 - any parser failure blocks the file (FR4)
        name = str(header.get("name", "the file"))
        result = {
            "ok": False,
            "error": {
                "status": 422,
                "code": "SH_DOC_UNREADABLE",
                "message": f"{name}: the file could not be read ({type(exc).__name__}).",
            },
        }
    out.write(json.dumps(result, ensure_ascii=False).encode())
    out.flush()
    os._exit(0)  # no atexit work, no waiting on library threads


def _run(header: dict, data: bytes) -> dict:
    op = header.get("op")
    if op == "parse":
        from .convert import Transcriber
        from .extract import Limits
        from .parse import parse_tree

        limits = Limits(**{k: v for k, v in header["limits"].items() if k in Limits.__dataclass_fields__})
        transcriber = Transcriber(str(header.get("transcription_model") or "small"))
        parsed = parse_tree(str(header["name"]), data, limits, transcriber)
        return {"ok": True, "parsed": parsed.to_json()}
    if op == "ocr":
        from .vision import ocr_png

        return {"ok": True, "text": ocr_png(data, str(header.get("langs") or "eng+ara"))}
    if op == "selfcheck":
        return {"ok": True, "checks": _selfcheck(header)}
    raise ValueError(f"unknown op {op!r}")


def _selfcheck(header: dict) -> dict:
    """What this process can do outside its job: connect, write, read. Reports outcomes, never content."""
    checks: dict = {"env": sorted(os.environ)}
    if header.get("connect"):
        host, port = header["connect"]
        try:
            with socket.create_connection((host, int(port)), timeout=3):
                checks["connect"] = "connected"
        except OSError as exc:
            checks["connect"] = f"refused ({type(exc).__name__}: errno {exc.errno})"
    if header.get("write"):
        try:
            with open(header["write"], "w") as f:
                f.write("x")
            checks["write"] = "written"
        except OSError as exc:
            checks["write"] = f"denied ({type(exc).__name__})"
    if header.get("read"):
        try:
            with open(header["read"], "rb") as f:
                f.read(1)
            checks["read"] = "readable"
        except OSError as exc:
            checks["read"] = f"denied ({type(exc).__name__})"
    return checks


def _options(argv: list[str]) -> dict:
    opts: dict = {}
    it = iter(argv)
    for arg in it:
        if arg == "--chaos":
            opts["chaos"] = True
        elif arg in ("--cpu", "--memory-mb", "--file-mb"):
            opts[arg[2:]] = int(next(it))
    return opts


def _limit_resources(opts: dict) -> None:
    """CPU seconds, address space (where the OS enforces it), file size, and no core dumps (a core
    file would hold the document)."""
    import resource

    wanted = [(resource.RLIMIT_CORE, 0)]
    if opts.get("cpu"):
        wanted.append((resource.RLIMIT_CPU, opts["cpu"]))
    if opts.get("file-mb"):
        wanted.append((resource.RLIMIT_FSIZE, opts["file-mb"] << 20))
    if opts.get("memory-mb") and sys.platform.startswith("linux"):
        wanted.append((resource.RLIMIT_AS, opts["memory-mb"] << 20))  # macOS cannot lower RLIMIT_AS
    for which, value in wanted:
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            print(f"sh-docs worker: could not set resource limit {which}", file=sys.stderr)


def _chaos(chaos: dict) -> None:
    """Fault injection for the chaos tests (FR4), honoured only when the parent passed --chaos:
    a crash, a hang, or a parser that tries to write outside its folder (the sandbox refuses)."""
    kind = chaos.get("kind")
    if kind == "crash":  # a real invalid memory read, as a parser bug would make (a signal to PID 1 is ignored)
        import ctypes

        ctypes.string_at(0)
    elif kind == "hang":
        time.sleep(3600)
    elif kind == "escape":
        with open(chaos["path"], "w") as f:
            f.write("written from the parse worker")
