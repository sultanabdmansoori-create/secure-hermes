"""Asynchronous document upload (interface I2): a job table, an atomic claim and a worker task.

    POST /v1/documents?mode=async   (or ``Prefer: respond-async``), one file
        → 202 {doc_id, job_id, status: "queued"}            Location: /v1/documents/{doc_id}
        → 409 {error: SH_DOC_DUPLICATE, doc_id, job_id}     same file, same session, already queued or read
    GET  /v1/documents/{doc_id}
        → 200 {doc_id, job_id, status: "queued" | "running"}
        → 200 {doc_id, job_id, status: "ready", document: {name, kind, label, ..., text}}
        → 403 / 413 / 415 / 422 / 503 {error, doc_id, job_id, status: "blocked"}   (malware, size, type,
          unreadable, scanner or worker down: the document's own error status)
        → 410 {error: SH_DOC_EXPIRED}    the gateway restarted before the document was read
        → 404 for an unknown document or another caller's

The architecture queues uploads in PostgreSQL (``SELECT … FOR UPDATE SKIP LOCKED``). Here the queue
is a SQLite table; a worker claims the oldest queued job inside ``BEGIN IMMEDIATE``, which takes
the database's write lock first, so two workers never claim the same job. Idempotency is on the
file's SHA-256 and the caller's session, as I2 specifies.

At rest, the upload, its name, the extracted text and the error message are sealed with
AES-256-GCM under a key that exists only in this process's memory (the doc id is the associated
data); the idempotency key is an HMAC under the same key, so the table holds no content hash
either. The upload itself is dropped as soon as its job ends, and rows go after 24 hours (NFR7).
After a restart the old key is gone: earlier rows are marked expired and their content dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .types import AttachmentError

if TYPE_CHECKING:
    from .service import DocumentService

log = logging.getLogger(__name__)

TTL_S = 24 * 3600  # NFR7: uploads at most 24 hours
_SCHEMA = """
CREATE TABLE IF NOT EXISTS doc_job (
    doc_id      TEXT PRIMARY KEY,
    job_id      TEXT NOT NULL UNIQUE,
    owner       TEXT NOT NULL,
    session     TEXT NOT NULL,
    dedupe      TEXT NOT NULL,      -- HMAC(owner, session, SHA-256 of the file) under the process key
    key_id      TEXT NOT NULL,      -- which process key sealed this row
    status      TEXT NOT NULL,      -- queued | running | ready | blocked | expired
    size        INTEGER NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    name        BLOB NOT NULL,      -- sealed
    data        BLOB,               -- sealed upload; NULL once the job has ended
    result      BLOB,               -- sealed {summary, text} when ready
    error       BLOB,               -- sealed {status, code, message} when blocked
    claimed_by  TEXT,
    created     REAL NOT NULL,
    updated     REAL NOT NULL,
    UNIQUE (owner, session, dedupe)
);
CREATE INDEX IF NOT EXISTS doc_job_queue ON doc_job (status, created);
"""
ACTIVE = ("queued", "running", "ready")


@dataclass
class Claimed:
    """A job a worker has claimed: its ids, the file name and the upload."""

    doc_id: str
    job_id: str
    name: str
    data: bytes


class DocumentJobs:
    """The job table and its workers. ``service`` returns the current DocumentService (or None)."""

    def __init__(
        self,
        path: Path,
        service: Callable[[], DocumentService | None],
        *,
        workers: int = 2,
        job_timeout_s: float = 120.0,
        poll_s: float = 1.0,
    ):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._service = service
        self._workers = workers
        self.job_timeout_s = job_timeout_s
        self._poll_s = poll_s
        key = AESGCM.generate_key(bit_length=256)
        self._aead, self._mac_key = AESGCM(key), hashlib.sha256(b"sh-docs dedupe" + key).digest()
        self.key_id = secrets.token_hex(8)
        self._tasks: list[asyncio.Task] = []
        self._wake = asyncio.Event()
        with contextlib.closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)
        self.expire_earlier()

    # ------------------------------------------------------------ the table

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)  # explicit transactions only
        db.execute("PRAGMA busy_timeout = 30000")
        return db

    def _seal(self, doc_id: str, value: bytes) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._aead.encrypt(nonce, value, doc_id.encode())

    def _open(self, doc_id: str, sealed: bytes) -> bytes:
        return self._aead.decrypt(sealed[:12], sealed[12:], doc_id.encode())

    def _dedupe(self, owner: str, session: str, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        return hmac.new(self._mac_key, f"{owner}\0{session}\0{digest}".encode(), hashlib.sha256).hexdigest()

    def submit(self, owner: str, session: str, name: str, data: bytes) -> tuple[dict, bool]:
        """Queue one upload. Returns (the job's view, True) or, for the same file in the same
        session already queued, running or read, (that job's view, False). A blocked or expired
        duplicate is queued again under its doc id (a scanner outage must not stick)."""
        now, dedupe = time.time(), self._dedupe(owner, session, data)
        with contextlib.closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT doc_id, job_id, status FROM doc_job WHERE owner = ? AND session = ? AND dedupe = ?",
                    (owner, session, dedupe),
                ).fetchone()
                if row is not None and row[2] in ACTIVE:
                    db.execute("COMMIT")
                    return {"doc_id": row[0], "job_id": row[1], "status": row[2]}, False
                doc_id = row[0] if row is not None else "doc_" + secrets.token_hex(12)
                job_id = "job_" + secrets.token_hex(12)
                db.execute("DELETE FROM doc_job WHERE doc_id = ?", (doc_id,))
                db.execute(
                    "INSERT INTO doc_job (doc_id, job_id, owner, session, dedupe, key_id, status, size, name, data,"
                    " created, updated) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
                    (doc_id, job_id, owner, session, dedupe, self.key_id, len(data),
                     self._seal(doc_id, name.encode()), self._seal(doc_id, data), now, now),
                )  # fmt: skip
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return {"doc_id": doc_id, "job_id": job_id, "status": "queued"}, True

    def wake(self) -> None:
        """Tell an idle worker task there is a job (call from the event loop; workers also poll)."""
        self._wake.set()

    def claim(self, worker: str) -> Claimed | None:
        """Atomically take the oldest queued job of this process (``BEGIN IMMEDIATE``), or None."""
        with contextlib.closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT doc_id, job_id, name, data FROM doc_job WHERE status = 'queued' AND key_id = ?"
                    " ORDER BY created LIMIT 1",
                    (self.key_id,),
                ).fetchone()
                if row is not None:
                    db.execute(
                        "UPDATE doc_job SET status = 'running', claimed_by = ?, attempts = attempts + 1, updated = ?"
                        " WHERE doc_id = ?",
                        (worker, time.time(), row[0]),
                    )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        if row is None:
            return None
        doc_id = row[0]
        return Claimed(doc_id, row[1], self._open(doc_id, row[2]).decode(), self._open(doc_id, row[3]))

    def finish(self, doc_id: str, result: dict | None = None, error: dict | None = None) -> None:
        """End a job: ``ready`` with its result, or ``blocked`` with its error. The upload is dropped."""
        status = "ready" if error is None else "blocked"
        sealed_result = self._seal(doc_id, json.dumps(result).encode()) if result is not None else None
        sealed_error = self._seal(doc_id, json.dumps(error).encode()) if error is not None else None
        with contextlib.closing(self._connect()) as db:
            db.execute(
                "UPDATE doc_job SET status = ?, data = NULL, result = ?, error = ?, updated = ? WHERE doc_id = ?",
                (status, sealed_result, sealed_error, time.time(), doc_id),
            )

    def get(self, owner: str, doc_id: str) -> dict | None:
        """The job as its owner sees it, or None (unknown, or another caller's)."""
        with contextlib.closing(self._connect()) as db:
            row = db.execute(
                "SELECT job_id, status, key_id, result, error FROM doc_job WHERE doc_id = ? AND owner = ?",
                (doc_id, owner),
            ).fetchone()
        if row is None:
            return None
        job_id, status, key_id, result, error = row
        view: dict = {"doc_id": doc_id, "job_id": job_id, "status": status}
        if status in ("ready", "blocked") and key_id != self.key_id:
            status = view["status"] = "expired"
        try:
            if status == "ready":
                view["document"] = json.loads(self._open(doc_id, result))
            elif status == "blocked":
                view["error"] = json.loads(self._open(doc_id, error))
        except (InvalidTag, TypeError, ValueError):
            view["status"] = "expired"
        return view

    def expire_earlier(self) -> int:
        """Rows sealed by an earlier process cannot be opened: drop their content, mark them expired."""
        with contextlib.closing(self._connect()) as db:
            cur = db.execute(
                "UPDATE doc_job SET status = 'expired', data = NULL, result = NULL, error = NULL, updated = ?"
                " WHERE key_id != ? AND status != 'expired'",
                (time.time(), self.key_id),
            )
            return cur.rowcount

    def purge(self, ttl_s: float = TTL_S) -> int:
        """Delete rows older than ``ttl_s`` (NFR7). Returns how many."""
        with contextlib.closing(self._connect()) as db:
            return db.execute("DELETE FROM doc_job WHERE created < ?", (time.time() - ttl_s,)).rowcount

    # ------------------------------------------------------------ the workers

    def start(self) -> None:
        """Start the worker tasks (in the running event loop)."""
        self._wake = asyncio.Event()
        self._tasks = [asyncio.create_task(self._run(f"{self.key_id}-{i}")) for i in range(self._workers)]

    async def close(self) -> None:
        """Stop the worker tasks."""
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await t
        self._tasks = []

    async def _run(self, worker: str) -> None:
        last_purge = 0.0
        while True:
            if time.monotonic() - last_purge > 600:
                last_purge = time.monotonic()
                await asyncio.to_thread(self.purge)
            job = await asyncio.to_thread(self.claim, worker)
            if job is None:
                self._wake.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), self._poll_s)
                continue
            await self.process(job)

    async def process(self, job: Claimed) -> None:
        """Read one claimed document and record the outcome. Every failure blocks it (FR4)."""
        from .service import render

        result = error = None
        try:
            service = self._service()
            if service is None:
                raise AttachmentError(503, "SH_DOCS_DISABLED", "the document service is not configured")
            att = await asyncio.wait_for(service.ingest_cached(job.name, job.data), self.job_timeout_s)
            result = {**att.summary(), "text": render(att)}
        except AttachmentError as exc:
            error = {"status": exc.status, "code": exc.code, "message": exc.message}
        except TimeoutError:
            error = {
                "status": 422,
                "code": "SH_DOC_PARSE_TIMEOUT",
                "message": f"{job.name}: reading the file took longer than {self.job_timeout_s:.0f} s, so it was "
                "blocked and nothing from it was used.",
            }
        except Exception:
            log.exception("document job %s failed", job.job_id)
            error = {"status": 500, "code": "SH_INTERNAL", "message": f"{job.name}: internal error while reading it"}
        await asyncio.to_thread(self.finish, job.doc_id, result, error)
