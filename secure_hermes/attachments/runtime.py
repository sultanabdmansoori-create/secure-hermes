"""How sh-docs runs in this process: where parsing happens and whether uploads are scanned for malware.

One ``DocsRuntime`` is shared by every ``DocumentService`` in the process (the gateway's, the
on-device lane's), so they all parse in the same isolated workers and scan with the same clamd.
The gateway configures it from its settings (``configure``); anything else (scripts, tests) gets
it from the environment on first use: ``SH_DOC_ISOLATION`` (default on; ``off`` parses in this
process) and ``SH_CLAMD_URL`` (unset: no malware scan).
"""

from __future__ import annotations

import atexit
import os
from dataclasses import dataclass

from .isolation import InProcessParser, IsolatedParser, WorkerLimits
from .scanner import MalwareScanner


@dataclass
class DocsRuntime:
    """The parser (isolated or in-process) and the malware scanner (None when not configured)."""

    parser: IsolatedParser | InProcessParser
    scanner: MalwareScanner | None = None

    async def readiness(self) -> dict:
        """Content-free state for /readyz: isolation mode and whether clamd answers."""
        scanner = "off"
        if self.scanner is not None:
            scanner = "ok" if await self.scanner.ping() else "unavailable"
        return {"isolation": self.parser.describe(), "malware_scanner": scanner}

    def close(self) -> None:
        """Stop the spare workers."""
        self.parser.close()


_current: DocsRuntime | None = None


def build(isolation: bool = True, clamd_url: str | None = None, timeout_s: float = 120.0) -> DocsRuntime:
    """A runtime with these settings (not installed as the process default)."""
    parser = IsolatedParser(WorkerLimits(timeout_s=timeout_s)) if isolation else InProcessParser()
    return DocsRuntime(parser, MalwareScanner(clamd_url) if clamd_url else None)


def configure(isolation: bool = True, clamd_url: str | None = None, timeout_s: float = 120.0) -> DocsRuntime:
    """Install the process-wide runtime (the gateway calls this at start-up) and start its workers."""
    global _current
    if _current is not None:
        _current.close()
    _current = build(isolation, clamd_url, timeout_s)
    _current.parser.warm(verify=True)
    return _current


def current() -> DocsRuntime:
    """The process-wide runtime, built from the environment the first time it is needed."""
    global _current
    if _current is None:
        off = os.environ.get("SH_DOC_ISOLATION", "on").strip().lower() in ("0", "off", "false", "no")
        _current = build(not off, os.environ.get("SH_CLAMD_URL", "").strip() or None)
    return _current


@atexit.register
def _close_at_exit() -> None:
    if _current is not None:
        _current.close()
