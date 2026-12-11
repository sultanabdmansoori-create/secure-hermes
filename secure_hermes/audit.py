"""Content-free persistence: request checkpoints, span counts, egress records and a hash-chained
audit log (architecture §H). No column holds message text, original values or tokens' values.

The architecture uses PostgreSQL 17; this deliverable uses SQLite with the same tables (ADR-8),
behind this one class, so the swap is local to this file.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS request (
    request_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, turn_id TEXT, level TEXT, level_source TEXT,
    profile TEXT, decision TEXT, reason TEXT, model_id TEXT, release_id TEXT, policy_version TEXT,
    created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS request_session ON request(session_id, created_at);
CREATE TABLE IF NOT EXISTS request_state (
    request_id TEXT NOT NULL, seq INTEGER NOT NULL, state TEXT NOT NULL, entered_at REAL NOT NULL,
    duration_ms REAL, error_code TEXT, PRIMARY KEY (request_id, seq));
CREATE TABLE IF NOT EXISTS span_stat (
    request_id TEXT NOT NULL, type TEXT NOT NULL, source TEXT NOT NULL, count INTEGER NOT NULL,
    mean_score REAL, PRIMARY KEY (request_id, type, source));
CREATE TABLE IF NOT EXISTS egress_record (
    request_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
    provider TEXT, model TEXT, cost_usd REAL, guard_result TEXT, attempts INTEGER, created_at REAL NOT NULL,
    cached_input_tokens INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS egress_created ON egress_record(created_at);
CREATE TABLE IF NOT EXISTS audit_event (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
    object_ref TEXT, detail TEXT, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS audit_ts ON audit_event(ts);
CREATE TABLE IF NOT EXISTS answer_review (
    message_ref TEXT NOT NULL, request_id TEXT NOT NULL, session_id TEXT NOT NULL, verdict TEXT NOT NULL,
    answer_sha256 TEXT, drafted_at REAL NOT NULL, reviewed_at REAL, PRIMARY KEY (message_ref, request_id));
CREATE INDEX IF NOT EXISTS answer_review_request ON answer_review(request_id);
"""

GENESIS = "0" * 64
_REQUEST_FIELDS = {"level", "level_source", "profile", "decision", "reason", "model_id"}
# A request whose last state is one of these has ended; any other was cut off (a crash, a kill).
TERMINAL_STATES = ("DONE", "BLOCKED", "FAILED", "LOCAL_DONE", "CRASHED")
# What a user may say about a draft answer (architecture §F "Human approval"); "edited" is
# recorded when the approved text differs from the drafted one.
REVIEW_VERDICTS = ("approved", "edited", "local_requested", "rejected")


class AuditStore:
    """Request checkpoints, span counts, egress records and the hash-chained audit log, in SQLite.

    Writes are serialised by a lock. No column holds message text or original values.
    """

    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(egress_record)")}
        if "cached_input_tokens" not in columns:  # a database from before the prompt-cache count
            self._db.execute("ALTER TABLE egress_record ADD COLUMN cached_input_tokens INTEGER NOT NULL DEFAULT 0")
        self._lock = threading.Lock()
        self._seq: dict[str, int] = {}
        # Called after each checkpoint commits, with (request_id, state, duration_ms, error_code,
        # fields): the per-turn tracer (ADR-38). An observer's error never fails the checkpoint.
        self.observers: list = []

    def close(self) -> None:
        """Close the database connection."""
        self._db.close()

    # ---------------------------------------------------------------- writes

    def open_request(
        self, request_id: str, session_id: str, turn_id: str | None, release_id: str, policy_version: str
    ) -> None:
        """Insert the request's row and its ``request.open`` audit event in one transaction."""
        with self._lock, self._db:
            self._db.execute("BEGIN")
            self._db.execute(
                "INSERT INTO request (request_id, session_id, turn_id, release_id, policy_version, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (request_id, session_id, turn_id, release_id, policy_version, time.time()),
            )
            self._append_event("gateway", "request.open", request_id, {})

    def checkpoint(
        self,
        request_id: str,
        state: str,
        duration_ms: float | None = None,
        error_code: str | None = None,
        *,
        payload_sha256: str | None = None,
        **fields,
    ) -> None:
        """Record a state transition and its audit event in one transaction.

        ``payload_sha256`` (at EGRESS_CHECKED) goes into the audit event, so a retried turn can show
        that it sent byte-identical masked content."""
        with self._lock, self._db:
            self._db.execute("BEGIN")
            seq = self._seq.get(request_id, 0) + 1
            self._seq[request_id] = seq
            self._db.execute(
                "INSERT INTO request_state VALUES (?,?,?,?,?,?)",
                (request_id, seq, state, time.time(), duration_ms, error_code),
            )
            if fields:
                unknown = set(fields) - _REQUEST_FIELDS
                if unknown:
                    raise ValueError(f"unknown request fields: {sorted(unknown)}")
                cols = ", ".join(f"{k} = ?" for k in fields)
                self._db.execute(f"UPDATE request SET {cols} WHERE request_id = ?", (*fields.values(), request_id))
            detail: dict = {"error_code": error_code} if error_code else {}
            if payload_sha256:
                detail["payload_sha256"] = payload_sha256
            self._append_event("gateway", f"state.{state}", request_id, detail)
            if state in TERMINAL_STATES:
                self._seq.pop(request_id, None)
        for observe in self.observers:
            try:
                observe(request_id, state, duration_ms, error_code, fields)
            except Exception:  # noqa: BLE001 - telemetry never blocks traffic
                pass

    def span_stats(self, request_id: str, stats: dict[tuple[str, str], list[float]]) -> None:
        """Store a request's span counts and mean scores per ``(type, source)``, replacing earlier rows.

        ``stats`` maps each ``(type, source)`` to ``[count, sum of scores]``.
        """
        with self._lock, self._db:
            self._db.executemany(
                "INSERT OR REPLACE INTO span_stat VALUES (?,?,?,?,?)",
                [(request_id, t, s, int(c), (total / c) if c else None) for (t, s), (c, total) in stats.items()],
            )

    def egress(
        self,
        request_id: str,
        payload: dict,
        *,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        guard_result: str,
        attempts: int,
        cached_input_tokens: int = 0,
    ) -> None:
        """Record one cloud call: the payload's SHA-256 (never the payload), usage (with the input
        tokens the provider's prompt cache served), cost, route and guard result."""
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO egress_record (request_id, payload_sha256, input_tokens, output_tokens,"
                " provider, model, cost_usd, guard_result, attempts, created_at, cached_input_tokens)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    request_id,
                    digest,
                    input_tokens,
                    output_tokens,
                    provider,
                    model,
                    cost_usd,
                    guard_result,
                    attempts,
                    time.time(),
                    cached_input_tokens,
                ),
            )

    def event(self, actor: str, action: str, object_ref: str | None, detail: dict | None = None) -> None:
        """Append one audit event to the hash chain; ``detail`` must be content-free."""
        with self._lock, self._db:
            self._db.execute("BEGIN")
            self._append_event(actor, action, object_ref, detail or {})

    def _append_event(self, actor: str, action: str, object_ref: str | None, detail: dict) -> None:
        row = self._db.execute("SELECT hash FROM audit_event ORDER BY event_id DESC LIMIT 1").fetchone()
        prev = row[0] if row else GENESIS
        ts = time.time()
        body = json.dumps([ts, actor, action, object_ref, detail], sort_keys=True)
        digest = hashlib.sha256((prev + body).encode()).hexdigest()
        self._db.execute(
            "INSERT INTO audit_event (ts, actor, action, object_ref, detail, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
            (ts, actor, action, object_ref, json.dumps(detail, sort_keys=True), prev, digest),
        )

    # ---------------------------------------------------------------- crash recovery

    def last_action(self, actions: tuple[str, ...]) -> str | None:
        """The most recent of these audit actions, or None when none was ever recorded."""
        marks = ",".join("?" * len(actions))
        with self._lock:
            row = self._db.execute(
                f"SELECT action FROM audit_event WHERE action IN ({marks}) ORDER BY event_id DESC LIMIT 1", actions
            ).fetchone()
        return row[0] if row else None

    def recover_interrupted(self) -> list[tuple[str, str]]:
        """At start-up: end every request a crash or kill left mid-way (architecture §F "Checkpoints").

        Each gets a terminal CRASHED state with ``interrupted_before_egress`` (nothing had left: a
        retry with the same turn id redoes it from the start, deterministically) or
        ``interrupted_after_egress`` (the provider was called: the turn failed, and the client
        retries it). Returns ``(request_id, error_code)`` pairs."""
        with self._lock:
            rows = self._db.execute(
                "SELECT s.request_id, s.state FROM request_state s JOIN ("
                " SELECT request_id, MAX(seq) AS seq FROM request_state GROUP BY request_id) last"
                " USING (request_id, seq)"
            ).fetchall()
        out = []
        for rid, state in rows:
            if state in TERMINAL_STATES:
                continue
            started = self._db.execute(
                "SELECT 1 FROM request_state WHERE request_id = ? AND state = 'STREAMING'", (rid,)
            ).fetchone()
            code = "interrupted_after_egress" if started else "interrupted_before_egress"
            self._seq[rid] = self._db.execute(
                "SELECT MAX(seq) FROM request_state WHERE request_id = ?", (rid,)
            ).fetchone()[0]
            self.checkpoint(rid, "CRASHED", error_code=code)
            out.append((rid, code))
        if out:
            self.event("gateway", "recovery.done", None, {"requests": len(out)})
        return out

    def interrupted_turn(self, session_id: str, turn_id: str) -> dict | None:
        """The newest earlier request of this turn that ended CRASHED or FAILED, if any: the one a
        retry with the same turn id continues. ``payload_sha256`` is what it had cleared to send."""
        row = self._db.execute(
            "SELECT r.request_id, s.state, s.error_code FROM request r JOIN request_state s USING (request_id)"
            " WHERE r.session_id = ? AND r.turn_id = ? AND s.state IN ('CRASHED', 'FAILED')"
            " ORDER BY r.created_at DESC LIMIT 1",
            (session_id, turn_id),
        ).fetchone()
        if row is None:
            return None
        rid, state, code = row
        checked = self._db.execute(
            "SELECT detail FROM audit_event WHERE object_ref = ? AND action = 'state.EGRESS_CHECKED'"
            " ORDER BY event_id DESC LIMIT 1",
            (rid,),
        ).fetchone()
        digest = json.loads(checked[0]).get("payload_sha256") if checked else None
        return {"request_id": rid, "state": state, "error_code": code, "payload_sha256": digest}

    # ---------------------------------------------------------------- human review of answers

    def draft_answer(self, message_ref: str, session_id: str, request_ids: list[str], answer_sha256: str) -> int:
        """Record an answer as a draft awaiting the user's review; returns how many of the given
        requests belong to the session (others are ignored). Content-free: a hash of the answer."""
        with self._lock, self._db:
            self._db.execute("BEGIN")
            owned = [
                rid
                for rid in dict.fromkeys(request_ids)
                if self._db.execute(
                    "SELECT 1 FROM request WHERE request_id = ? AND (session_id = ? OR substr(session_id, 1, ?) = ?)",
                    (rid, session_id, len(session_id) + 1, session_id + "."),
                ).fetchone()
            ]
            now = time.time()
            self._db.executemany(
                "INSERT OR REPLACE INTO answer_review VALUES (?,?,?,?,?,?,NULL)",
                [(message_ref, rid, session_id, "draft", answer_sha256, now) for rid in owned],
            )
            if owned:
                self._append_event("portal", "answer.draft", owned[-1], {"requests": len(owned)})
        return len(owned)

    def review_answer(self, message_ref: str, session_id: str, verdict: str, answer_sha256: str | None) -> str | None:
        """Record the user's verdict on a drafted answer; returns the verdict recorded, or None when
        there is no such draft in this session. Approving text that differs from the draft
        (the user edited it) is recorded as "edited"."""
        if verdict not in REVIEW_VERDICTS:
            raise ValueError(f"verdict must be one of {REVIEW_VERDICTS}")
        with self._lock, self._db:
            self._db.execute("BEGIN")
            rows = self._db.execute(
                "SELECT request_id, answer_sha256 FROM answer_review WHERE message_ref = ? AND session_id = ?"
                " ORDER BY drafted_at, request_id",
                (message_ref, session_id),
            ).fetchall()
            if not rows:
                return None
            if verdict == "approved" and answer_sha256 and rows[-1][1] and answer_sha256 != rows[-1][1]:
                verdict = "edited"
            self._db.execute(
                "UPDATE answer_review SET verdict = ?, reviewed_at = ? WHERE message_ref = ? AND session_id = ?",
                (verdict, time.time(), message_ref, session_id),
            )
            self._append_event("user", f"answer.{verdict}", rows[-1][0], {"requests": len(rows)})
        return verdict

    # ---------------------------------------------------------------- reads and maintenance

    def verify_chain(self) -> bool:
        """Recompute every hash; False if any audit row was altered, removed or reordered."""
        prev = GENESIS
        for ts, actor, action, ref, detail, prev_hash, digest in self._db.execute(
            "SELECT ts, actor, action, object_ref, detail, prev_hash, hash FROM audit_event ORDER BY event_id"
        ):
            body = json.dumps([ts, actor, action, ref, json.loads(detail)], sort_keys=True)
            if prev_hash != prev or hashlib.sha256((prev + body).encode()).hexdigest() != digest:
                return False
            prev = digest
        return True

    def export(self, since: float = 0.0, after_id: int = 0, limit: int = 1000) -> tuple[list[dict], bool]:
        """Audit events for a SIEM (ADR-34): those after ``since`` (a Unix time) and after event
        ``after_id``, in hash-chain order, at most ``limit``; and whether the whole chain verifies.

        Each event carries exactly what its hash covers, so a SIEM can re-verify the chain itself:
        ``hash = sha256(prev_hash + json.dumps([ts, actor, action, object_ref, detail], sort_keys=True))``.
        Content-free like every audit row: actors, actions, request ids, codes and counts.
        """
        with self._lock:  # no half-written transaction of another thread is read
            rows = self._db.execute(
                "SELECT event_id, ts, actor, action, object_ref, detail, prev_hash, hash FROM audit_event"
                " WHERE ts > ? AND event_id > ? ORDER BY event_id LIMIT ?",
                (since, after_id, limit),
            ).fetchall()
            chain_ok = self.verify_chain()
        events = [
            {
                "event_id": event_id,
                "ts": ts,
                "actor": actor,
                "action": action,
                "object_ref": ref,
                "detail": json.loads(detail),
                "prev_hash": prev_hash,
                "hash": digest,
            }
            for event_id, ts, actor, action, ref, detail, prev_hash, digest in rows
        ]
        return events, chain_ok

    def states(self, request_id: str) -> list[str]:
        """The states a request has passed through, in order."""
        return [
            r[0]
            for r in self._db.execute(
                "SELECT state FROM request_state WHERE request_id = ? ORDER BY seq", (request_id,)
            )
        ]

    def request(self, request_id: str) -> dict | None:
        """The request's row as a dict, or None if there is no such request."""
        cur = self._db.execute("SELECT * FROM request WHERE request_id = ?", (request_id,))
        row = cur.fetchone()
        return dict(zip([c[0] for c in cur.description], row, strict=True)) if row else None

    def session_requests(self, session_id: str, since: float = 0.0) -> list[dict]:
        """Content-free view of a session's requests, including its per-conversation sub-sessions."""
        out = []
        rows = self._db.execute(
            "SELECT r.request_id, r.session_id, r.created_at, r.level, r.level_source, r.decision, r.reason,"
            " r.model_id,"
            " e.input_tokens, e.output_tokens, e.cost_usd, e.attempts FROM request r"
            " LEFT JOIN egress_record e USING (request_id)"
            " WHERE (r.session_id = ? OR substr(r.session_id, 1, ?) = ?) AND r.created_at >= ?"
            " ORDER BY r.created_at",
            (session_id, len(session_id) + 1, session_id + ".", since),
        ).fetchall()
        for rid, sid, created, level, source, decision, reason, model, tin, tout, cost, attempts in rows:
            spans = {
                t: int(c)
                for t, c in self._db.execute(
                    "SELECT type, SUM(count) FROM span_stat WHERE request_id = ? GROUP BY type", (rid,)
                )
            }
            states = [
                s
                for (s,) in self._db.execute(
                    "SELECT state FROM request_state WHERE request_id = ? ORDER BY seq", (rid,)
                )
            ]
            err = self._db.execute(
                "SELECT error_code FROM request_state WHERE request_id = ? AND error_code IS NOT NULL"
                " ORDER BY seq DESC",
                (rid,),
            ).fetchone()
            total = self._db.execute(
                "SELECT duration_ms FROM request_state WHERE request_id = ? AND state IN ('DONE','LOCAL_DONE')", (rid,)
            ).fetchone()
            review = self._db.execute(
                "SELECT verdict FROM answer_review WHERE request_id = ? ORDER BY drafted_at DESC LIMIT 1", (rid,)
            ).fetchone()
            out.append(
                {
                    "request_id": rid,
                    "session_id": sid,
                    "created_at": created,
                    "level": level,
                    "level_source": source,
                    "error_code": err[0] if err else None,
                    "decision": decision,
                    "reason": reason,
                    "model": model,
                    "masked_spans": spans,
                    "input_tokens": tin,
                    "output_tokens": tout,
                    "cost_usd": cost,
                    "attempts": attempts,
                    "states": states,
                    "duration_ms": total[0] if total else None,
                    "review": review[0] if review else None,
                }
            )
        return out

    def purge(self, older_than_s: float = 30 * 86_400) -> int:
        """Retention (NFR7): drop request metadata older than 30 days. Audit rows are kept
        (the chain must stay verifiable); production rolls them into monthly aggregates."""
        cutoff = time.time() - older_than_s
        with self._lock, self._db:
            self._db.execute("BEGIN")
            old = [r[0] for r in self._db.execute("SELECT request_id FROM request WHERE created_at < ?", (cutoff,))]
            for table in ("request_state", "span_stat", "egress_record", "answer_review", "request"):
                self._db.executemany(f"DELETE FROM {table} WHERE request_id = ?", [(r,) for r in old])
        return len(old)
