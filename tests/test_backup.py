"""Encrypted backups of the gateway's database and the restore drill (secure_hermes.backup, §K)."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from secure_hermes.audit import AuditStore
from secure_hermes.backup import (
    BackupError,
    backups,
    create_backup,
    drill_log,
    load_key,
    open_backup,
    periodic_backup,
    read_header,
    restore_drill,
)


@pytest.fixture
def live(tmp_path):
    """A gateway database with requests, checkpoints, an egress record and audit events, kept open
    (WAL mode) as the running gateway keeps it."""
    store = AuditStore(tmp_path / "dev.db")
    for i in range(3):
        rid = f"req-{i}"
        store.open_request(rid, "sess-alpha", None, "rel", "2026.12.07")
        store.checkpoint(rid, "SANITIZED", 12.0, level="CONFIDENTIAL")
        store.checkpoint(rid, "DONE", 900.0)
    store.egress("req-0", {"messages": ["[PERSON_1]"]}, provider="p", model="m", input_tokens=10, output_tokens=5,
                 cost_usd=0.001, guard_result="pass", attempts=1)  # fmt: skip
    store.event("gateway", "retention.purge", None, {"vaults": 1})
    yield store
    store.close()


def live_path(store: AuditStore) -> Path:
    return Path(store.path)


@pytest.fixture
def paths(tmp_path):
    return tmp_path / "backups", tmp_path / "keys" / "backup.key"


def test_backup_is_encrypted_private_and_records_counts(live, paths):
    out, key = paths
    path = create_backup(live_path(live), out, key)
    assert key.stat().st_mode & 0o777 == 0o600 and len(key.read_bytes()) == 32
    assert path.stat().st_mode & 0o777 == 0o600
    blob = path.read_bytes()
    assert b"sess-alpha" not in blob and b"SQLite format 3" not in blob and b"request.open" not in blob
    header = read_header(path)
    assert header["counts"] == {
        "request": 3,
        "request_state": 6,
        "span_stat": 0,
        "egress_record": 1,
        "audit_event": 10,
        "answer_review": 0,  # every table of the audit database is counted, so a restore checks them all
    }
    assert header["source"] == "dev.db" and header["audit_head"]["event_id"] == 10


def test_restore_drill_passes_and_its_log_has_no_paths(live, paths, tmp_path):
    out, key = paths
    create_backup(live_path(live), out, key)
    live.event("gateway", "after.backup", None, {})  # the live database moves on; the backup does not
    report = restore_drill(backups(out)[-1], key)
    assert report["passed"] and report["integrity"] == "ok" and report["chain_ok"] and report["counts_ok"]
    assert report["counts"]["audit_event"] == 10
    assert set(report["steps_ms"]) == {"decrypt", "write", "integrity_check", "row_counts", "audit_chain"}
    log = drill_log(report)
    assert "result            PASS" in log and str(tmp_path) not in log and "/Users/" not in log


def test_an_altered_file_or_wrong_key_is_refused(live, paths, tmp_path):
    out, key = paths
    path = create_backup(live_path(live), out, key)
    blob = bytearray(path.read_bytes())
    blob[-20] ^= 1
    path.write_bytes(bytes(blob))
    with pytest.raises(BackupError, match="altered"):
        open_backup(path, load_key(key))
    other = create_backup(live_path(live), out, key)
    with pytest.raises(BackupError, match="wrong key"):
        open_backup(other, b"\0" * 32)
    raw = other.read_bytes().replace(b'"request": 3', b'"request": 4')  # the header is authenticated too
    other.write_bytes(raw)
    with pytest.raises(BackupError):
        open_backup(other, load_key(key))


def test_a_broken_audit_chain_fails_the_drill(live, paths):
    out, key = paths
    db = sqlite3.connect(live_path(live))
    db.execute("UPDATE audit_event SET action = 'state.DONE' WHERE event_id = 2")  # a rewritten row
    db.commit()
    db.close()
    report = restore_drill(create_backup(live_path(live), out, key), key)
    assert report["integrity"] == "ok" and report["counts_ok"] and not report["chain_ok"] and not report["passed"]
    assert "audit chain       BROKEN" in drill_log(report) and "result            FAIL" in drill_log(report)


def test_newest_fourteen_are_kept(live, paths):
    out, key = paths
    made = [create_backup(live_path(live), out, key) for _ in range(16)]
    assert backups(out) == made[-14:]


def test_a_key_others_can_read_is_refused(live, paths):
    out, key = paths
    create_backup(live_path(live), out, key)
    os.chmod(key, 0o644)
    with pytest.raises(BackupError, match="chmod 600"):
        create_backup(live_path(live), out, key)
    with pytest.raises(BackupError, match="no backup key"):
        load_key(key.with_name("absent.key"))


def test_periodic_backup_waits_for_its_interval(live, paths):
    out, key = paths
    assert periodic_backup(live_path(live), 600, out, key) is not None
    assert periodic_backup(live_path(live), 600, out, key) is None
    assert periodic_backup(live_path(live), 0, out, key) is not None
