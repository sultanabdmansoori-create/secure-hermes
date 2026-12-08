"""File retention (NFR7): the content copies Secure Hermes keeps on disk are deleted on schedule.

* ``var/uploads``: files dropped for the agent to read. The architecture keeps gateway copies of
  uploads at most 24 hours (§H), the same TTL as the vault.
* ``var/workspace``: the files Hermes writes (the portal's Library). They hold restored values, so
  they are the user's Hermes volume in the architecture, purged after 30 days without change.

* Hermes's session store (``state.db`` under its home): sessions with no message for 30 days are
  deleted with their messages and transcript files, as Hermes's own ``delete_session`` does (§H:
  "purged after 30 days inactive").
* Open WebUI's chats (``var/webui/webui.db``): chats not updated for 30 days are deleted with their
  messages, links, comments and shares, as Open WebUI's own ``delete_chat_by_id`` does.

Both databases belong to applications that keep running, so each purge works in batches of short
``BEGIN IMMEDIATE`` transactions with a busy timeout, re-checks inside the transaction that a chat
or session is still idle, and gives up until the next round when the other application holds the
lock. Neither function ever creates a database. The browser's own saved chats (localStorage) remain
outside the server.
"""

from __future__ import annotations

import glob
import logging
import re
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

log = logging.getLogger(__name__)

UPLOADS_TTL_S = 24 * 3600
WORKSPACE_TTL_S = 30 * 86_400
HISTORY_TTL_S = 30 * 86_400  # Hermes sessions and Open WebUI chats: 30 days without activity
BATCH = 50  # sessions or chats per transaction, so the other application waits milliseconds
BUSY_TIMEOUT_S = 2.0
_SAFE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,200}")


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


def _connect(path: Path) -> sqlite3.Connection | None:
    """A connection to another application's live SQLite file, or None if there is none.

    ``mode=rw`` never creates the file; foreign keys are enforced, as both applications do."""
    if not path.is_file():
        return None
    db = sqlite3.connect(f"file:{quote(str(path))}?mode=rw", uri=True, timeout=BUSY_TIMEOUT_S, isolation_level=None)
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _chunks(ids: list[str]) -> Iterator[list[str]]:
    for i in range(0, len(ids), BATCH):
        yield ids[i : i + BATCH]


def _marks(ids: list) -> str:
    return ",".join("?" * len(ids))


def _in_transaction(db: sqlite3.Connection, work) -> list[str]:
    """Run ``work(db)`` in one short write transaction; returns what it returns (the ids deleted)."""
    db.execute("BEGIN IMMEDIATE")
    try:
        done = work(db)
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    return done


def _purge_batches(db_path: Path, idle_sql: str, cutoff: float, delete, what: str) -> list[str]:
    """Find idle rows with ``idle_sql``, then delete them batch by batch with ``delete(db, ids, cutoff)``,
    which re-checks idleness inside its transaction. A locked or failing database ends the round."""
    removed: list[str] = []
    try:
        db = _connect(db_path)
        if db is None:
            return removed
        try:
            idle = [row[0] for row in db.execute(idle_sql, (cutoff,))]
            for chunk in _chunks(idle):
                removed += _in_transaction(db, lambda d, c=chunk: delete(d, c, cutoff))
        finally:
            db.close()
    except sqlite3.Error as exc:  # locked by the application, or a schema this code does not know
        log.warning("retention: %s purge stopped this round after %d (%s)", what, len(removed), type(exc).__name__)
    return removed


# ----------------------------------------------------------------------------- Hermes sessions

# Last activity: the newest message, else the session's start (or end).
_HERMES_IDLE = (
    "SELECT s.id FROM sessions s WHERE max(s.started_at, coalesce(s.ended_at, 0),"
    " coalesce((SELECT max(m.timestamp) FROM messages m WHERE m.session_id = s.id), 0)) < ?"
)


def _delete_hermes(db: sqlite3.Connection, ids: list[str], cutoff: float) -> list[str]:
    still = [r[0] for r in db.execute(f"{_HERMES_IDLE} AND s.id IN ({_marks(ids)})", (cutoff, *ids))]
    if still:
        q = _marks(still)
        # As Hermes's delete_session: children are orphaned, not deleted; messages go before the session.
        db.execute(f"UPDATE sessions SET parent_session_id = NULL WHERE parent_session_id IN ({q})", still)
        db.execute(f"DELETE FROM messages WHERE session_id IN ({q})", still)  # its triggers clear the FTS index
        db.execute(f"DELETE FROM sessions WHERE id IN ({q})", still)
    return still


def _remove_session_files(sessions_dir: Path, ids: list[str]) -> int:
    """The transcript files Hermes keeps per session (``<id>.json``, ``<id>.jsonl``, request dumps)."""
    removed = 0
    if not sessions_dir.is_dir():
        return removed
    for sid in ids:
        if not _SAFE_ID.fullmatch(sid):
            continue
        dumps = sessions_dir.glob(f"request_dump_{glob.escape(sid)}_*.json")
        for path in (sessions_dir / f"{sid}.json", sessions_dir / f"{sid}.jsonl", *dumps):
            try:
                if path.is_file() and not path.is_symlink():
                    path.unlink()
                    removed += 1
            except OSError:
                pass
    return removed


def purge_hermes_sessions(state_db: Path | None, older_than_s: float = HISTORY_TTL_S, now: float | None = None) -> int:
    """Delete Hermes sessions with no message for ``older_than_s`` from its ``state.db`` (§H, NFR7),
    with their messages and transcript files; transcript files in ``sessions/`` unchanged for as
    long go too. ``state_db`` None or absent: nothing to do. Returns the number of sessions deleted."""
    if state_db is None:
        return 0
    removed = _purge_batches(state_db, _HERMES_IDLE, (now or time.time()) - older_than_s, _delete_hermes, "Hermes")
    sessions_dir = state_db.parent / "sessions"
    files = _remove_session_files(sessions_dir, removed) + purge_older_than(sessions_dir, older_than_s, now)
    if removed or files:
        log.info("retention: %d Hermes sessions and %d transcript files purged", len(removed), files)
    return len(removed)


# ---------------------------------------------------------------------------- Open WebUI chats


def _seconds(column: str) -> str:
    """A timestamp column in seconds; Open WebUI writes seconds, some tables nanoseconds."""
    return f"(CASE WHEN {column} > 1e15 THEN {column} / 1e9 WHEN {column} > 1e12 THEN {column} / 1e3 ELSE {column} END)"


_WEBUI_IDLE = f"SELECT id FROM chat WHERE {_seconds('coalesce(updated_at, created_at, 0)')} < ?"
# What Open WebUI's delete_chat_by_id removes with a chat, in its order; a step runs only when the
# tables it names exist (Open WebUI versions differ).
_WEBUI_STEPS = (
    (("automation_run",), "UPDATE automation_run SET chat_id = NULL WHERE chat_id IN ({q})"),
    (("notification",), "DELETE FROM notification WHERE resource_type = 'chat' AND resource_id IN ({q})"),
    (
        ("comment_reaction", "comment"),
        "DELETE FROM comment_reaction WHERE comment_id IN"
        " (SELECT id FROM comment WHERE resource_type = 'chat' AND resource_id IN ({q}))",
    ),
    (("comment",), "DELETE FROM comment WHERE resource_type = 'chat' AND resource_id IN ({q})"),
    (("chat_message",), "DELETE FROM chat_message WHERE chat_id IN ({q})"),
    (("chatidtag",), "DELETE FROM chatidtag WHERE chat_id IN ({q})"),
    (("chat_view_state",), "DELETE FROM chat_view_state WHERE chat_id IN ({q})"),
    (("chat_file",), "DELETE FROM chat_file WHERE chat_id IN ({q})"),
    (("shared_chat",), "DELETE FROM shared_chat WHERE chat_id IN ({q})"),
)


def _delete_webui_tags(db: sqlite3.Connection, ids: list[str], q: str) -> None:
    """The chats' tag links, then the tags no resource carries any more (Open WebUI's delete_resource_tags)."""
    used = db.execute(
        f"SELECT DISTINCT user_id, tag_id FROM resource_tag WHERE resource_type = 'chat' AND resource_id IN ({q})", ids
    ).fetchall()
    db.execute(f"DELETE FROM resource_tag WHERE resource_type = 'chat' AND resource_id IN ({q})", ids)
    db.executemany(
        "DELETE FROM tag WHERE user_id = ? AND id = ? AND NOT EXISTS"
        " (SELECT 1 FROM resource_tag r WHERE r.user_id = tag.user_id AND r.tag_id = tag.id)",
        used,
    )


def _delete_webui(db: sqlite3.Connection, ids: list[str], cutoff: float) -> list[str]:
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    still = [r[0] for r in db.execute(f"{_WEBUI_IDLE} AND id IN ({_marks(ids)})", (cutoff, *ids))]
    if not still:
        return still
    q = _marks(still)
    for needs, sql in _WEBUI_STEPS:
        if tables.issuperset(needs):
            db.execute(sql.format(q=q), still)
    if {"resource_tag", "tag"} <= tables:
        _delete_webui_tags(db, still, q)
    db.execute(f"DELETE FROM chat WHERE id IN ({q})", still)
    return still


def purge_webui_chats(webui_db: Path | None, older_than_s: float = HISTORY_TTL_S, now: float | None = None) -> int:
    """Delete Open WebUI chats not updated for ``older_than_s`` from ``webui.db`` (§H, NFR7), with
    what Open WebUI deletes with a chat. Files users uploaded stay in Open WebUI's file store, as
    when a user deletes a chat. ``webui_db`` None or absent: nothing to do. Returns the count."""
    if webui_db is None:
        return 0
    removed = _purge_batches(webui_db, _WEBUI_IDLE, (now or time.time()) - older_than_s, _delete_webui, "Open WebUI")
    if removed:
        log.info("retention: %d Open WebUI chats purged", len(removed))
    return len(removed)
