"""Encrypted backups of the gateway's content-free database, and the restore drill (architecture §K).

The architecture archives PostgreSQL's WAL, takes a nightly encrypted base backup and drills a
restore monthly; the vault and the uploads are not backed up, by design (a lost vault means the
affected answers are withheld). Here the database is SQLite (ADR-8), so:

* :func:`create_backup` copies the live database with SQLite's online backup API (a consistent
  snapshot while the gateway keeps writing; the source is opened read-only), encrypts the copy
  with AES-256-GCM under a 32-byte key in ``var/keys/backup.key`` (created with mode 0600 on first
  use) and keeps the newest 14. Each file starts with a content-free header, authenticated with
  the data: when it was made, the row count of each table, the audit chain's head and the SHA-256
  of the plaintext.
* :func:`restore_drill` decrypts a backup into a temporary folder, checks the SHA-256, runs
  ``PRAGMA integrity_check``, compares the row counts with the header, verifies the audit hash
  chain with ``AuditStore.verify_chain`` and times each step.

Losing the key loses every backup: keep a copy of it offline, apart from the backups.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .audit import AuditStore

MAGIC = b"SHBACKUP1\n"
NONCE_BYTES = 12
KEY_BYTES = 32
KEEP = 14
PATTERN = "secure_hermes-*.db.enc"
REPO_ROOT = Path(__file__).resolve().parent.parent
BACKUPS_DIR = REPO_ROOT / "var" / "backups"
KEY_PATH = REPO_ROOT / "var" / "keys" / "backup.key"
TABLES = ("request", "request_state", "span_stat", "egress_record", "audit_event", "answer_review")


class BackupError(RuntimeError):
    """A backup cannot be made or read: no key, a key others can read, a damaged or altered file."""


def load_key(path: Path, create: bool = False) -> bytes:
    """The AES-256 key; with ``create``, a new random one is written first if there is none (mode 0600).

    A key file that group or others can read is refused."""
    if create and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:  # another process made it first
            pass
        else:
            with os.fdopen(fd, "wb") as f:
                f.write(secrets.token_bytes(KEY_BYTES))
    if not path.is_file():
        raise BackupError(f"no backup key {path.name}: make a backup first, or restore the key")
    if path.stat().st_mode & 0o077:
        raise BackupError(f"{path.name} can be read by other users; chmod 600 it")
    key = path.read_bytes()
    if len(key) != KEY_BYTES:
        raise BackupError(f"{path.name} must hold {KEY_BYTES} bytes (AES-256)")
    return key


def online_copy(db_path: Path, dest: Path) -> None:
    """Copy a live SQLite database with the online backup API, reading the source read-only."""
    if not db_path.is_file():
        raise BackupError(f"no database at {db_path.name}")
    src = sqlite3.connect(f"file:{quote(str(db_path))}?mode=ro", uri=True, timeout=10)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def describe(db_path: Path) -> dict:
    """Content-free facts about a gateway database: row counts per table and the audit chain's head."""
    db = sqlite3.connect(f"file:{quote(str(db_path))}?mode=ro", uri=True)
    try:
        present = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        counts = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES if t in present}
        head = None
        if "audit_event" in present:
            row = db.execute("SELECT event_id, hash FROM audit_event ORDER BY event_id DESC LIMIT 1").fetchone()
            head = {"event_id": row[0], "hash": row[1]} if row else None
    finally:
        db.close()
    return {"counts": counts, "audit_head": head}


def _seal(key: bytes, header: dict, data: bytes) -> bytes:
    head = json.dumps(header, sort_keys=True).encode()
    prefix = MAGIC + len(head).to_bytes(4, "big") + head
    nonce = secrets.token_bytes(NONCE_BYTES)
    return prefix + nonce + AESGCM(key).encrypt(nonce, data, prefix)


def read_header(path: Path) -> dict:
    """A backup's header (content-free), without the key; not yet authenticated."""
    with path.open("rb") as f:
        if f.read(len(MAGIC)) != MAGIC:
            raise BackupError(f"{path.name} is not a Secure Hermes backup")
        size = int.from_bytes(f.read(4), "big")
        return json.loads(f.read(size))


def open_backup(path: Path, key: bytes) -> tuple[dict, bytes]:
    """Decrypt a backup: (header, database bytes). The GCM tag covers the header and the data."""
    blob = path.read_bytes()
    if not blob.startswith(MAGIC):
        raise BackupError(f"{path.name} is not a Secure Hermes backup")
    size = int.from_bytes(blob[len(MAGIC) : len(MAGIC) + 4], "big")
    end = len(MAGIC) + 4 + size
    prefix, nonce, sealed = blob[:end], blob[end : end + NONCE_BYTES], blob[end + NONCE_BYTES :]
    try:
        data = AESGCM(key).decrypt(nonce, sealed, prefix)
    except InvalidTag as exc:
        raise BackupError(f"{path.name}: wrong key, or the file was altered") from exc
    return json.loads(prefix[len(MAGIC) + 4 :]), data


def backups(out_dir: Path) -> list[Path]:
    """The backups in ``out_dir``, oldest first (their names carry the UTC time they were made)."""
    return sorted(out_dir.glob(PATTERN)) if out_dir.is_dir() else []


def prune(out_dir: Path, keep: int = KEEP) -> list[Path]:
    """Delete all but the newest ``keep`` backups; returns those deleted."""
    old = backups(out_dir)[:-keep] if keep > 0 else []
    for path in old:
        path.unlink(missing_ok=True)
    return old


def create_backup(db_path: Path, out_dir: Path, key_path: Path, keep: int = KEEP) -> Path:
    """Back up the gateway's database: online copy, AES-256-GCM, newest ``keep`` kept. Returns the file."""
    start = time.perf_counter()
    key = load_key(key_path, create=True)
    made = datetime.now(UTC)
    with TemporaryDirectory(prefix="sh-backup-") as tmp:
        snap = Path(tmp) / "snapshot.db"
        online_copy(db_path, snap)
        facts = describe(snap)
        data = snap.read_bytes()
    header = {
        "format": 1,
        "created_at": made.isoformat(timespec="seconds"),
        "source": db_path.name,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "sqlite_version": sqlite3.sqlite_version,
        **facts,
        "backup_ms": round((time.perf_counter() - start) * 1000, 1),
    }
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = out_dir / f"secure_hermes-{made.strftime('%Y%m%dT%H%M%S%fZ')}.db.enc"
    part = target.with_name(target.name + ".part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(_seal(key, header, data))
    os.replace(part, target)
    prune(out_dir, keep)
    return target


def periodic_backup(
    db_path: Path, every_s: float, out_dir: Path = BACKUPS_DIR, key_path: Path = KEY_PATH, keep: int = KEEP
) -> Path | None:
    """A backup when the newest one is older than ``every_s``, else None: for the gateway's purge
    loop, so the recovery point is at most ``every_s`` old (``keep`` sets how far back they reach)."""
    newest = backups(out_dir)
    if newest and time.time() - newest[-1].stat().st_mtime < every_s:
        return None
    return create_backup(db_path, out_dir, key_path, keep)


def _integrity(db_path: Path) -> str:
    db = sqlite3.connect(db_path)
    try:
        return "; ".join(r[0] for r in db.execute("PRAGMA integrity_check"))
    finally:
        db.close()


def _chain(db_path: Path) -> bool:
    store = AuditStore(db_path)
    try:
        return store.verify_chain()
    finally:
        store.close()


def restore_drill(backup: Path, key_path: Path) -> dict:
    """Restore ``backup`` into a temporary folder and check it; returns a content-free report with
    ``passed`` and the time of each step in milliseconds. The restored copy is deleted afterwards."""
    report: dict = {"backup": backup.name, "encrypted_bytes": backup.stat().st_size, "steps_ms": {}}
    steps = report["steps_ms"]
    start = t = time.perf_counter()

    def lap(name: str) -> None:
        nonlocal t
        now = time.perf_counter()
        steps[name] = round((now - t) * 1000, 1)
        t = now

    header, data = open_backup(backup, load_key(key_path))
    report["header"] = header
    lap("decrypt")
    report["sha256_ok"] = hashlib.sha256(data).hexdigest() == header["sha256"]
    with TemporaryDirectory(prefix="sh-restore-") as tmp:
        restored = Path(tmp) / "restored.db"
        fd = os.open(restored, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        lap("write")
        report["integrity"] = _integrity(restored)
        lap("integrity_check")
        facts = describe(restored)
        report["counts"] = facts["counts"]
        report["counts_ok"] = facts["counts"] == header["counts"] and facts["audit_head"] == header["audit_head"]
        lap("row_counts")
        report["chain_ok"] = _chain(restored)
        lap("audit_chain")
    report["total_ms"] = round((time.perf_counter() - start) * 1000, 1)
    report["passed"] = bool(
        report["sha256_ok"] and report["integrity"] == "ok" and report["counts_ok"] and report["chain_ok"]
    )
    return report


def drill_log(report: dict, now: datetime | None = None) -> str:
    """The drill report as the plain-text log kept in ``results/`` (no paths, no content)."""
    now = now or datetime.now(UTC)
    h = report["header"]
    age_h = (now - datetime.fromisoformat(h["created_at"])).total_seconds() / 3600
    head = h.get("audit_head") or {}
    s = report["steps_ms"]
    lines = [
        f"Secure Hermes restore drill, {now.isoformat(timespec='seconds')}",
        f"backup            {report['backup']} (made {h['created_at']}, {age_h:.1f} h before the drill)",
        f"source            {h['source']}, SQLite {h['sqlite_version']}, online backup in {h['backup_ms']} ms",
        f"size              {report['encrypted_bytes']} bytes encrypted, {h['bytes']} bytes restored",
        f"decrypt           {s['decrypt']} ms (AES-256-GCM; the tag covers header and data)",
        f"sha256            {'match' if report['sha256_ok'] else 'MISMATCH'} ({h['sha256'][:16]}...)",
        f"write             {s['write']} ms",
        f"integrity_check   {report['integrity']} ({s['integrity_check']} ms)",
        f"row counts        {'match the backup record' if report['counts_ok'] else 'DIFFER from the backup record'}"
        f" ({s['row_counts']} ms)",
    ]
    lines += [f"  {t:<15} {report['counts'].get(t)} (recorded {h['counts'].get(t)})" for t in h["counts"]]
    lines += [
        f"audit chain       {'valid' if report['chain_ok'] else 'BROKEN'} over {report['counts'].get('audit_event')}"
        f" events, head event {head.get('event_id')} ({s['audit_chain']} ms)",
        f"total             {report['total_ms']} ms",
        f"result            {'PASS' if report['passed'] else 'FAIL'}",
    ]
    return "\n".join(lines) + "\n"
