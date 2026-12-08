"""NFR7 retention of the content copies on disk and the front ends' chat history (secure_hermes.retention,
app.purge_once)."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import replace

import pytest

from secure_hermes import retention
from secure_hermes.app import purge_once
from secure_hermes.retention import (
    HISTORY_TTL_S,
    UPLOADS_TTL_S,
    purge_hermes_sessions,
    purge_older_than,
    purge_webui_chats,
)


def _aged(path, seconds):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    t = time.time() - seconds
    os.utime(path, (t, t))
    return path


def test_old_files_go_and_recent_ones_stay(tmp_path):
    old = _aged(tmp_path / "inbox" / "old.docx", UPLOADS_TTL_S + 60)
    new = _aged(tmp_path / "inbox" / "new.docx", 60)
    assert purge_older_than(tmp_path, UPLOADS_TTL_S) == 1
    assert not old.exists() and new.exists()


def test_symlinks_are_removed_never_followed(tmp_path):
    outside = _aged(tmp_path / "outside" / "keep.txt", UPLOADS_TTL_S + 60)
    root = tmp_path / "uploads"
    root.mkdir()
    (root / "link.txt").symlink_to(outside)
    purge_older_than(root, UPLOADS_TTL_S)
    assert outside.exists() and not (root / "link.txt").is_symlink()


def test_missing_folder_is_not_an_error(tmp_path):
    assert purge_older_than(tmp_path / "absent", 1) == 0


def test_purge_round_covers_uploads_and_workspace_and_is_audited(gateway):
    up = _aged(gateway.settings.uploads_dir / "a.pdf", UPLOADS_TTL_S + 60)
    ws_recent = _aged(gateway.settings.workspace_dir / "brief.md", UPLOADS_TTL_S + 60)  # kept: 30-day rule
    counts = purge_once(gateway)
    assert counts["uploads"] == 1 and counts["workspace"] == 0
    assert not up.exists() and ws_recent.exists()
    actions = [a for (a,) in gateway.audit._db.execute("SELECT action FROM audit_event")]
    assert "retention.purge" in actions


# ------------------------------------------------------------------ Hermes sessions, Open WebUI chats
# The schemas below are Hermes v0.14.0's state.db and Open WebUI 0.13.5's chat tables, as read
# (read-only) from the running applications; the rows are synthetic.

DAY = 86_400
NOW = 1_796_700_000.0

HERMES_SCHEMA = """
CREATE TABLE schema_version (version INTEGER NOT NULL);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, user_id TEXT, model TEXT, model_config TEXT, system_prompt TEXT,
    parent_session_id TEXT, started_at REAL NOT NULL, ended_at REAL, end_reason TEXT, message_count INTEGER DEFAULT 0,
    tool_call_count INTEGER DEFAULT 0, input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0, cache_write_tokens INTEGER DEFAULT 0, reasoning_tokens INTEGER DEFAULT 0,
    billing_provider TEXT, billing_base_url TEXT, billing_mode TEXT, estimated_cost_usd REAL, actual_cost_usd REAL,
    cost_status TEXT, cost_source TEXT, pricing_version TEXT, title TEXT, api_call_count INTEGER DEFAULT 0,
    handoff_state TEXT, handoff_platform TEXT, handoff_error TEXT,
    FOREIGN KEY (parent_session_id) REFERENCES sessions(id));
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL REFERENCES sessions(id), role TEXT NOT NULL,
    content TEXT, tool_call_id TEXT, tool_calls TEXT, tool_name TEXT, timestamp REAL NOT NULL, token_count INTEGER,
    finish_reason TEXT, reasoning TEXT, reasoning_content TEXT, reasoning_details TEXT, codex_reasoning_items TEXT,
    codex_message_items TEXT, platform_message_id TEXT, observed INTEGER DEFAULT 0);
CREATE TABLE state_meta (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX idx_sessions_parent ON sessions(parent_session_id);
CREATE INDEX idx_messages_session ON messages(session_id, timestamp);
CREATE VIRTUAL TABLE messages_fts USING fts5(content);
CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (
        new.id, COALESCE(new.content, '') || ' ' || COALESCE(new.tool_name, '') || ' ' || COALESCE(new.tool_calls, ''));
END;
CREATE TRIGGER messages_fts_delete AFTER DELETE ON messages BEGIN
    DELETE FROM messages_fts WHERE rowid = old.id;
END;
CREATE VIRTUAL TABLE messages_fts_trigram USING fts5(content, tokenize='trigram');
CREATE TRIGGER messages_fts_trigram_insert AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts_trigram(rowid, content) VALUES (
        new.id, COALESCE(new.content, '') || ' ' || COALESCE(new.tool_name, '') || ' ' || COALESCE(new.tool_calls, ''));
END;
CREATE TRIGGER messages_fts_trigram_delete AFTER DELETE ON messages BEGIN
    DELETE FROM messages_fts_trigram WHERE rowid = old.id;
END;
"""

WEBUI_SCHEMA = """
CREATE TABLE chat (
    id VARCHAR NOT NULL, user_id VARCHAR, title TEXT, created_at BIGINT, updated_at BIGINT, share_id TEXT,
    archived BOOLEAN, chat JSON, pinned BOOLEAN, meta JSON DEFAULT '{}' NOT NULL, folder_id TEXT, tasks JSON,
    summary TEXT, last_read_at BIGINT, current_message_id TEXT, variables JSON, timer_at BIGINT,
    PRIMARY KEY (id), UNIQUE (share_id));
CREATE TABLE chat_message (
    id TEXT NOT NULL, chat_id TEXT NOT NULL, user_id TEXT, role TEXT NOT NULL, parent_id TEXT, content JSON,
    output JSON, model_id TEXT, files JSON, sources JSON, embeds JSON, done BOOLEAN, status_history JSON, error JSON,
    usage JSON, created_at BIGINT, updated_at BIGINT, context_summary TEXT, meta JSON, data JSON,
    PRIMARY KEY (id), FOREIGN KEY(chat_id) REFERENCES chat (id) ON DELETE CASCADE);
CREATE TABLE "file" (
    id VARCHAR NOT NULL, user_id VARCHAR, filename TEXT, meta JSON, created_at BIGINT, hash TEXT, data JSON,
    updated_at BIGINT, path TEXT, PRIMARY KEY (id));
CREATE TABLE chat_file (
    id TEXT NOT NULL, user_id TEXT NOT NULL, chat_id TEXT NOT NULL, file_id TEXT NOT NULL, message_id TEXT,
    created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL, PRIMARY KEY (id),
    CONSTRAINT uq_chat_file_chat_file UNIQUE (chat_id, file_id),
    FOREIGN KEY(chat_id) REFERENCES chat (id) ON DELETE CASCADE,
    FOREIGN KEY(file_id) REFERENCES file (id) ON DELETE CASCADE);
CREATE TABLE shared_chat (
    id TEXT NOT NULL, chat_id TEXT NOT NULL, user_id TEXT NOT NULL, title TEXT, chat JSON, created_at BIGINT,
    updated_at BIGINT, PRIMARY KEY (id), FOREIGN KEY(chat_id) REFERENCES chat (id) ON DELETE CASCADE);
CREATE TABLE chatidtag (
    id VARCHAR NOT NULL, tag_name VARCHAR, chat_id VARCHAR, user_id VARCHAR, timestamp BIGINT, PRIMARY KEY (id));
CREATE TABLE "tag" (
    id VARCHAR NOT NULL, name VARCHAR, user_id VARCHAR, meta JSON, CONSTRAINT pk_id_user_id PRIMARY KEY (id, user_id));
CREATE TABLE resource_tag (
    id TEXT NOT NULL, resource_type TEXT NOT NULL, resource_id TEXT NOT NULL, tag_id TEXT NOT NULL,
    user_id TEXT NOT NULL, created_at BIGINT NOT NULL, PRIMARY KEY (id),
    CONSTRAINT uq_resource_tag UNIQUE (resource_type, resource_id, tag_id));
CREATE TABLE comment (
    id TEXT NOT NULL, user_id TEXT, resource_type TEXT NOT NULL, resource_id TEXT NOT NULL, parent_id TEXT,
    reply_to_id TEXT, content TEXT NOT NULL, target_type TEXT, target_id TEXT, meta JSON, created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL, deleted_at BIGINT, PRIMARY KEY (id));
CREATE TABLE comment_reaction (
    id TEXT NOT NULL, user_id TEXT NOT NULL, comment_id TEXT NOT NULL, name TEXT NOT NULL, created_at BIGINT NOT NULL,
    PRIMARY KEY (id), CONSTRAINT uq_comment_reaction UNIQUE (comment_id, user_id, name));
CREATE TABLE notification (
    id TEXT NOT NULL, user_id TEXT NOT NULL, event_type TEXT NOT NULL, event_key TEXT NOT NULL,
    actor_type TEXT NOT NULL, actor_id TEXT, resource_type TEXT, resource_id TEXT, object_type TEXT, object_id TEXT,
    data JSON NOT NULL, seen_at BIGINT, read_at BIGINT, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL,
    PRIMARY KEY (id));
CREATE TABLE chat_view_state (
    user_id TEXT NOT NULL, chat_id TEXT NOT NULL, state JSON NOT NULL, updated_at BIGINT NOT NULL,
    PRIMARY KEY (user_id, chat_id));
CREATE TABLE automation_run (
    id TEXT NOT NULL, automation_id TEXT NOT NULL, chat_id TEXT, status TEXT NOT NULL, error TEXT,
    created_at BIGINT NOT NULL, PRIMARY KEY (id));
"""


def _db(path, schema):
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(schema)
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _session(db, sid, started_days_ago, message_days_ago=(), parent=None):
    db.execute(
        "INSERT INTO sessions (id, source, started_at, parent_session_id) VALUES (?, 'api', ?, ?)",
        (sid, NOW - started_days_ago * DAY, parent),
    )
    for days in message_days_ago:
        db.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, 'user', 'memo text', ?)",
            (sid, NOW - days * DAY),
        )


@pytest.fixture
def hermes(tmp_path):
    home = tmp_path / "hermes-api-home"
    home.mkdir()
    db = _db(home / "state.db", HERMES_SCHEMA)
    _session(db, "api-old", 45, [44, 40])  # idle for 40 days
    _session(db, "api-revived", 45, [44, 2])  # old, but a message 2 days ago
    _session(db, "api-child", 35, [1], parent="api-old")  # continues the old one; active
    _session(db, "api-empty", 31)  # started 31 days ago, never used
    sessions = home / "sessions"
    for name in ("api-old.json", "request_dump_api-old_20261020_101010_1.json", "api-revived.json"):
        _aged(sessions / name, 60 * DAY)
    yield home / "state.db", db
    db.close()


def test_hermes_sessions_idle_30_days_go_with_their_messages_and_files(hermes):
    path, db = hermes
    assert purge_hermes_sessions(path, HISTORY_TTL_S, now=NOW) == 2
    assert {r[0] for r in db.execute("SELECT id FROM sessions")} == {"api-revived", "api-child"}
    assert db.execute("SELECT parent_session_id FROM sessions WHERE id = 'api-child'").fetchone()[0] is None
    assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 3
    assert db.execute("SELECT count(*) FROM messages_fts").fetchone()[0] == 3  # the search index follows
    assert db.execute("SELECT count(*) FROM messages_fts_trigram").fetchone()[0] == 3
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    sessions = path.parent / "sessions"
    assert not (sessions / "api-old.json").exists()
    assert not (sessions / "request_dump_api-old_20261020_101010_1.json").exists()
    assert not (sessions / "api-revived.json").exists()  # transcript unchanged for 60 days: purged by age
    assert purge_hermes_sessions(path, HISTORY_TTL_S, now=NOW) == 0


def test_a_missing_store_is_not_created_and_a_locked_one_is_left_for_the_next_round(tmp_path, hermes, monkeypatch):
    assert purge_hermes_sessions(tmp_path / "absent" / "state.db") == 0
    assert not (tmp_path / "absent").exists()
    assert purge_hermes_sessions(None) == 0 and purge_webui_chats(None) == 0
    path, _ = hermes
    monkeypatch.setattr(retention, "BUSY_TIMEOUT_S", 0.05)
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # Hermes is writing
    try:
        assert purge_hermes_sessions(path, HISTORY_TTL_S, now=NOW) == 0
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert purge_hermes_sessions(path, HISTORY_TTL_S, now=NOW) == 2


def _chat(db, cid, updated_days_ago, unit=1):
    t = int((NOW - updated_days_ago * DAY) * unit)
    db.execute(
        "INSERT INTO chat (id, user_id, title, created_at, updated_at, chat, meta) VALUES (?, 'u1', 'memo', ?, ?, '{}', '{}')",
        (cid, t, t),
    )
    db.execute(
        "INSERT INTO chat_message (id, chat_id, user_id, role, content, created_at, updated_at) VALUES (?, ?, 'u1', 'user', '\"memo text\"', ?, ?)",
        (f"m-{cid}", cid, t, t),
    )


@pytest.fixture
def webui(tmp_path):
    db = _db(tmp_path / "webui.db", WEBUI_SCHEMA)
    _chat(db, "old", 31)
    _chat(db, "old-ns", 40, unit=10**9)  # a timestamp in nanoseconds
    _chat(db, "recent", 3)
    t = int(NOW)
    db.execute(
        "INSERT INTO file (id, user_id, filename, created_at, updated_at) VALUES ('f1', 'u1', 'a.pdf', ?, ?)", (t, t)
    )
    db.execute("INSERT INTO chat_file VALUES ('cf1', 'u1', 'old', 'f1', 'm-old', ?, ?)", (t, t))
    db.execute("INSERT INTO shared_chat VALUES ('s1', 'old', 'u1', 'memo', '{}', ?, ?)", (t, t))
    db.execute("INSERT INTO chat_view_state VALUES ('u1', 'old', '{}', ?)", (t,))
    db.execute("INSERT INTO chatidtag VALUES ('ct1', 'legal', 'old', 'u1', ?)", (t,))
    db.execute("INSERT INTO tag VALUES ('legal', 'Legal', 'u1', '{}'), ('shared', 'Shared', 'u1', '{}')")
    db.execute(
        "INSERT INTO resource_tag VALUES ('r1', 'chat', 'old', 'legal', 'u1', ?), ('r2', 'chat', 'old', 'shared', 'u1', ?),"
        " ('r3', 'chat', 'recent', 'shared', 'u1', ?)",
        (t, t, t),
    )
    db.execute(
        "INSERT INTO comment (id, user_id, resource_type, resource_id, content, created_at, updated_at) VALUES ('c1', 'u1', 'chat', 'old', 'note', ?, ?)",
        (t, t),
    )
    db.execute("INSERT INTO comment_reaction VALUES ('cr1', 'u2', 'c1', 'like', ?)", (t,))
    db.execute(
        "INSERT INTO notification (id, user_id, event_type, event_key, actor_type, resource_type, resource_id, data, created_at, updated_at)"
        " VALUES ('n1', 'u2', 'comment', 'k1', 'user', 'chat', 'old', '{}', ?, ?)",
        (t, t),
    )
    db.execute("INSERT INTO automation_run VALUES ('a1', 'auto', 'old', 'done', NULL, ?)", (t,))
    yield tmp_path / "webui.db", db
    db.close()


def test_webui_chats_not_updated_for_30_days_go_with_what_open_webui_deletes(webui):
    path, db = webui
    assert purge_webui_chats(path, HISTORY_TTL_S, now=NOW) == 2

    def count(table):
        return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    assert [r[0] for r in db.execute("SELECT id FROM chat")] == ["recent"]
    assert count("chat_message") == 1 and count("chat_file") == 0 and count("shared_chat") == 0
    assert count("chat_view_state") == 0 and count("chatidtag") == 0 and count("comment") == 0
    assert count("comment_reaction") == 0 and count("notification") == 0
    assert [r[0] for r in db.execute("SELECT id FROM tag")] == ["shared"]  # still on the recent chat
    assert count("resource_tag") == 1 and count("file") == 1  # uploads stay in Open WebUI's file store
    assert db.execute("SELECT chat_id FROM automation_run").fetchone()[0] is None
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_purge_round_covers_history_and_audits_counts_only(gateway, hermes, webui):
    gateway.settings = replace(
        gateway.settings, hermes_state_db=hermes[0], webui_db=webui[0], hermes_history_ttl_s=30 * DAY
    )
    counts = purge_once(gateway)
    assert counts["hermes_sessions"] >= 2 and counts["webui_chats"] >= 2  # NOW is in the past: all idle by now
    detail = gateway.audit._db.execute(
        "SELECT detail FROM audit_event WHERE action = 'retention.purge' ORDER BY event_id DESC"
    ).fetchone()[0]
    assert json.loads(detail) == counts and "memo" not in detail and "api-old" not in detail


def test_the_purge_round_makes_the_nightly_backup_next_to_the_database(gateway):
    from dataclasses import replace

    from secure_hermes.backup import backups, open_backup

    gateway.settings = replace(gateway.settings, backup_every_s=86_400)
    first = purge_once(gateway)
    out = gateway.settings.db_path.parent / "backups"
    assert first["backup"] == 1 and len(backups(out)) == 1
    assert purge_once(gateway)["backup"] == 0  # the newest is less than a day old
    key = (gateway.settings.db_path.parent / "keys" / "backup.key").read_bytes()
    header, data = open_backup(backups(out)[0], key)
    assert data.startswith(b"SQLite format 3") and header["sha256"]


def test_a_failed_backup_is_counted_and_never_stops_the_purge(gateway, monkeypatch):
    from dataclasses import replace

    import secure_hermes.app as app_mod

    def broken(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(app_mod, "periodic_backup", broken)
    gateway.settings = replace(gateway.settings, backup_every_s=86_400)
    counts = purge_once(gateway)
    assert "backup" not in counts and "vaults" in counts
    assert gateway.metrics._values["sh_backup_failures_total"][()] == 1
