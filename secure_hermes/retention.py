"""File retention (NFR7): the content copies Secure Hermes keeps on disk are deleted on schedule.

* ``var/uploads``: files dropped for the agent to read. The architecture keeps gateway copies of
  uploads at most 24 hours (§H), the same TTL as the vault.
* ``var/workspace``: the files Hermes writes (the portal's Library). They hold restored values, so
  they are the user's Hermes volume in the architecture, purged after 30 days without change.

Hermes's own session store (``state.db``) and the browser's chat history are outside the gateway;
see docs/TRACEABILITY.md (NFR7) for what is not purged by this build.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

log = logging.getLogger(__name__)

UPLOADS_TTL_S = 24 * 3600
WORKSPACE_TTL_S = 30 * 86_400


def purge_older_than(root: Path, older_than_s: float, now: float | None = None) -> int:
    """Delete regular files under ``root`` not modified for ``older_than_s``; then empty folders.

    Symlinks are removed, never followed, so a link cannot make the purge delete outside ``root``.
    Returns the number of files removed.
    """
    if not root.is_dir():
        return 0
    cutoff = (now or time.time()) - older_than_s
    removed = 0
    for path in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):  # deepest first
        try:
            if path.is_symlink() or (path.is_file() and path.stat().st_mtime < cutoff):
                path.unlink()
                removed += 1
            elif path.is_dir() and path.stat().st_mtime < cutoff and not any(path.iterdir()):
                path.rmdir()
        except OSError as exc:  # a file in use or already gone: try again next round
            log.warning("retention: could not remove %s (%s)", path.name, type(exc).__name__)
    return removed
