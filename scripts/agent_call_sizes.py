#!/usr/bin/env python3
"""How large are the model calls the Hermes agent makes? Evidence for the input cap (DECISIONS.md,
Parameters and why).

Reads the gateway's content-free audit database (by default the one `make up` writes,
var/dev.db) and reports the input tokens of every cloud call made for a Hermes runtime session
(the portal's and the stress and files-in-and-out checks', whose session ids start with
"portal-"), as the provider counted them. Only counts leave this script; the database holds no
message content.

    python scripts/agent_call_sizes.py [--db var/dev.db] [--out results/agent-call-sizes-<date>.json]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def percentile(xs: list[int], q: float) -> int:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=ROOT / "var" / "dev.db")
    ap.add_argument("--out", type=Path, default=ROOT / "results" / f"agent-call-sizes-{date.today()}.json")
    args = ap.parse_args()
    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT e.input_tokens, e.output_tokens, e.created_at FROM egress_record e "
        "JOIN request r ON r.request_id = e.request_id "
        "WHERE r.session_id LIKE '%portal-%' AND e.input_tokens > 0"
    ).fetchall()
    if not rows:
        print("no agent calls recorded in", args.db)
        return 1
    tokens_in = [r[0] for r in rows]
    summary = {
        "database": args.db.name,
        "agent_cloud_calls": len(rows),
        "first_call": date.fromtimestamp(min(r[2] for r in rows)).isoformat(),
        "last_call": date.fromtimestamp(max(r[2] for r in rows)).isoformat(),
        "input_tokens": {
            "median": int(statistics.median(tokens_in)),
            "p90": percentile(tokens_in, 0.9),
            "p99": percentile(tokens_in, 0.99),
            "max": max(tokens_in),
        },
        "output_tokens_max": max(r[1] or 0 for r in rows),
        "calls_over_8000_input_tokens": sum(t > 8000 for t in tokens_in),
        "note": "Input tokens as the provider counted them, for cloud calls of Hermes runtime sessions.",
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
