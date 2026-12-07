#!/usr/bin/env python3
"""Ship the gateway's content-free audit events to a SIEM (ADR-34).

Polls ``GET /admin/audit/export`` with the operator key (``SH_ADMIN_KEYS``, from the environment
or ``.env``) and appends every new event as one JSON line to a file, for a log forwarder to ship:
a Fluent Bit ``tail`` input or a Splunk Universal Forwarder ``monitor`` stanza on that file. With
``--out -`` the lines go to standard output instead. Each line is one audit event with its hash and
the previous event's hash, so the SIEM can check the chain itself (recipe in
``AuditStore.export``).

The position (last event id and its timestamp) is kept in a state file, so a restart resumes where
it stopped. Delivery is at least once: after a crash between writing lines and saving the state,
those lines are written again; the ``hash`` field identifies duplicates.

When the gateway reports that its hash chain does not verify (a row was altered or removed), a
line ``{"action": "siem_export.chain_broken", ...}`` is written once, for the SIEM to alert on, and
``--once`` exits with code 2.

    python scripts/siem_export.py                        # poll every 30 s into var/siem/audit.jsonl
    python scripts/siem_export.py --once --out -         # one pass to standard output
    python scripts/siem_export.py --since 1765065600     # first run: start from a Unix time
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import time
from pathlib import Path
from typing import TextIO

import httpx
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
EXPORT_PATH = "/admin/audit/export"


class ExportError(RuntimeError):
    """The gateway's answer was not a complete export."""


def operator_key(env_file: Path) -> str:
    """The first operator key, from the environment or the .env file (only that variable is read)."""
    raw = os.environ.get("SH_ADMIN_KEYS") or dotenv_values(env_file).get("SH_ADMIN_KEYS") or ""
    keys = [k.strip() for k in raw.split(",") if k.strip()]
    if not keys:
        raise SystemExit("SH_ADMIN_KEYS is not set (environment or .env): the export needs an operator key")
    return keys[0]


def read_state(path: Path) -> dict:
    """The saved position: ``after_id`` (last event exported), ``since`` (its time), ``chain_ok``."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def write_state(path: Path, state: dict) -> None:
    """Save the position atomically (write a temporary file, then rename it)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def fetch(client: httpx.Client, key: str, params: dict) -> tuple[list[dict], dict]:
    """One page of events and the trailer ``{"chain_ok": ..., "count": n}``."""
    r = client.get(EXPORT_PATH, params=params, headers={"Authorization": f"Bearer {key}"})
    if r.status_code != 200:
        try:
            code = r.json()["error"]["code"]
        except (ValueError, KeyError, TypeError):
            code = r.text[:120]
        raise ExportError(f"HTTP {r.status_code}: {code}")
    lines = [json.loads(line) for line in r.text.splitlines() if line.strip()]
    if not lines or "chain_ok" not in lines[-1]:
        raise ExportError("the export has no trailer line: incomplete answer")
    events, trailer = lines[:-1], lines[-1]
    if trailer.get("count") != len(events):
        raise ExportError(f"the trailer counts {trailer.get('count')} events but {len(events)} arrived")
    return events, trailer


def export_once(
    client: httpx.Client, key: str, out: TextIO, state_path: Path, *, limit: int = 1000, since: float = 0.0
) -> tuple[int, bool]:
    """Export every event not yet exported, page by page; returns (events written, chain verified)."""
    state = read_state(state_path)
    written, chain_ok = 0, True
    while True:
        after_id = int(state.get("after_id") or 0)
        # After the first event the id is the cursor: it follows the chain, while timestamps can
        # repeat or go back with the clock.
        params = {"limit": limit, "after_id": after_id} if after_id else {"limit": limit, "since": since}
        events, trailer = fetch(client, key, params)
        chain_ok = chain_ok and bool(trailer["chain_ok"])
        if events:
            out.write("".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in events))
            out.flush()
            with contextlib.suppress(OSError, ValueError):  # stdout, a pipe or a test buffer
                os.fsync(out.fileno())
            state.update(after_id=events[-1]["event_id"], since=events[-1]["ts"])
            written += len(events)
        if not chain_ok and state.get("chain_ok", True):
            # Once per break, not on every poll: the SIEM alerts on this line.
            alert = {"action": "siem_export.chain_broken", "ts": time.time(), "after_id": state.get("after_id")}
            out.write(json.dumps(alert, separators=(",", ":")) + "\n")
            out.flush()
            print("siem_export: the gateway's audit hash chain does NOT verify", file=sys.stderr)
        state.update(chain_ok=chain_ok, polled_at=time.time())
        write_state(state_path, state)
        if len(events) < limit:
            return written, chain_ok


def _open_out(path: str) -> TextIO:
    if path == "-":
        return sys.stdout
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p.open("a", encoding="utf-8")  # reopened each pass, so the forwarder can rotate it


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("SH_GATEWAY_URL", "http://127.0.0.1:8787"))
    ap.add_argument("--out", default=str(ROOT / "var" / "siem" / "audit.jsonl"), help="JSONL file, or - for stdout")
    ap.add_argument("--state", type=Path, default=ROOT / "var" / "siem" / "export-state.json")
    ap.add_argument("--interval", type=float, default=30.0, help="seconds between polls")
    ap.add_argument("--limit", type=int, default=1000, help="events per request (1-5000)")
    ap.add_argument("--since", type=float, default=0.0, help="first run only: export events after this Unix time")
    ap.add_argument("--once", action="store_true", help="export what is new, then exit")
    ap.add_argument("--env", type=Path, default=ROOT / ".env")
    args = ap.parse_args()
    if not 1 <= args.limit <= 5000:
        ap.error("--limit must be between 1 and 5000")

    key = operator_key(args.env)
    with httpx.Client(base_url=args.url, timeout=60) as client:
        while True:
            try:
                out = _open_out(args.out)
                try:
                    n, chain_ok = export_once(client, key, out, args.state, limit=args.limit, since=args.since)
                finally:
                    if out is not sys.stdout:
                        out.close()
                print(f"siem_export: {n} new events, chain_ok={chain_ok}", file=sys.stderr)
                if args.once:
                    return 0 if chain_ok else 2
            except (httpx.HTTPError, ExportError) as exc:
                print(f"siem_export: {type(exc).__name__}: {exc}", file=sys.stderr)
                if args.once:
                    return 1
            time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
