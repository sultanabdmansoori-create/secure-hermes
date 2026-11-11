#!/usr/bin/env python3
"""Sustained load test for NFR4: N concurrent sessions at an aggregate rate for D minutes.

Each simulated session behaves like a Hermes conversation: the first turn is a synthetic memo
from the EXP-1 set, then up to three follow-up turns that resend the growing history (as Hermes
does), then a new conversation with a new session id. Requests are streamed over HTTP to a
running gateway, so this measures the whole system: detection, Core42 classification, guard,
Foundry, restoration.

    python scripts/loadtest.py --sessions 20 --rate 1.0 --minutes 30 --pid <gateway pid>

Outputs results/load-<timestamp>/requests.jsonl, resources.jsonl and summary.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
FOLLOW_UPS = {
    "en": [
        "Summarise the key facts in two sentences.",
        "Who is the contact person, and how can they be reached?",
        "Draft a one-line internal note confirming the decision.",
    ],
    "ar": [
        "لخّص الحقائق الرئيسية في جملتين.",
        "من هو الشخص المسؤول عن التواصل، وكيف يمكن الوصول إليه؟",
        "اكتب ملاحظة داخلية من سطر واحد تؤكد القرار.",
    ],
}


def pct(xs, q):
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, round(q * (len(xs) - 1)))], 1)


async def one_turn(client, key, session, messages):
    t0 = time.perf_counter()
    first = None
    parts = []
    rec = {"session": session, "turn": sum(m["role"] == "user" for m in messages), "t_start": time.time()}
    try:
        async with client.stream(
            "POST",
            "/v1/chat/completions",
            json={"stream": True, "messages": messages},
            headers={"Authorization": f"Bearer {key}", "X-SH-Session": session},
        ) as r:
            rec.update(status=r.status_code, lane=r.headers.get("x-sh-lane"), level=r.headers.get("x-sh-level"))
            if r.status_code != 200:
                body = (await r.aread()).decode("utf-8", "replace")
                try:
                    rec["error"] = json.loads(body)["error"]["code"]
                except Exception:  # noqa: BLE001
                    rec["error"] = body[:120]
            else:
                async for line in r.aiter_lines():
                    if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                        continue
                    chunk = json.loads(line[5:])
                    if "error" in chunk:
                        rec["error"] = chunk["error"].get("code")
                        continue
                    for ch in chunk.get("choices") or []:
                        text = (ch.get("delta") or {}).get("content")
                        if text:
                            first = first or time.perf_counter()
                            parts.append(text)
    except httpx.HTTPError as exc:
        rec.update(status=0, error=type(exc).__name__)
    end = time.perf_counter()
    rec.update(
        e2e_ms=(end - t0) * 1000,
        ttft_ms=((first or end) - t0) * 1000,
        ok=rec.get("status") == 200 and "error" not in rec,
        answer_chars=len("".join(parts)),
    )
    return rec, "".join(parts)


async def session_worker(idx, args, client, key, items, out, stop_at):
    rng = random.Random(1000 + idx)
    interval = args.sessions / args.rate  # seconds between this session's turns
    await asyncio.sleep(idx * interval / args.sessions)  # stagger the sessions
    next_due = time.monotonic()
    while time.monotonic() < stop_at:
        item = rng.choice(items)
        session = f"load-{idx}-{uuid.uuid4().hex[:8]}"
        messages = [{"role": "user", "content": item["text"]}]
        for turn in range(1 + args.followups):
            now = time.monotonic()
            if now >= stop_at:
                return
            if next_due > now:
                await asyncio.sleep(next_due - now)
            lag = max(0.0, time.monotonic() - next_due)
            next_due += interval
            rec, answer = await one_turn(client, key, session, messages)
            rec.update(lang=item["lang"], lag_s=round(lag, 2))
            out.append(rec)
            if not rec["ok"]:
                break
            messages = messages + [
                {"role": "assistant", "content": answer},
                {"role": "user", "content": FOLLOW_UPS[item["lang"]][turn % 3]},
            ]


async def sample_resources(pid, out, stop_at, every=10.0):
    while time.monotonic() < stop_at:
        try:
            # One ~10 ms call every 10 s; blocking the loop that briefly does not skew the load.
            line = subprocess.run(  # noqa: ASYNC221
                ["ps", "-o", "rss=,%cpu=", "-p", str(pid)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split()
            out.append({"t": time.time(), "rss_mb": round(int(line[0]) / 1024, 1), "cpu_pct": float(line[1])})
        except (subprocess.CalledProcessError, IndexError, ValueError):
            pass
        await asyncio.sleep(every)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8787")
    ap.add_argument("--sessions", type=int, default=20)
    ap.add_argument("--rate", type=float, default=1.0, help="aggregate requests per second")
    ap.add_argument("--minutes", type=float, default=30)
    ap.add_argument("--followups", type=int, default=3)
    ap.add_argument("--data", type=Path, default=ROOT / "experiments" / "data" / "exp1.jsonl")
    ap.add_argument("--pid", type=int, default=0, help="gateway process id, to sample CPU and memory")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    load_dotenv(ROOT / ".env")
    key = os.environ["SH_GATEWAY_KEYS"].split(",")[0]
    items = [json.loads(line) for line in args.data.open(encoding="utf-8")]
    out_dir = args.out or ROOT / "results" / f"load-{datetime.now():%Y%m%d-%H%M%S}"
    out_dir.mkdir(parents=True, exist_ok=True)

    records, resources = [], []
    t0 = time.monotonic()
    stop_at = t0 + args.minutes * 60
    limits = httpx.Limits(max_connections=args.sessions + 5)
    async with httpx.AsyncClient(base_url=args.url, timeout=120, limits=limits) as client:
        tasks = [session_worker(i, args, client, key, items, records, stop_at) for i in range(args.sessions)]
        if args.pid:
            tasks.append(sample_resources(args.pid, resources, stop_at))
        await asyncio.gather(*tasks)
    wall = time.monotonic() - t0

    ok = [r for r in records if r["ok"]]
    errors: dict[str, int] = {}
    for r in records:
        if not r["ok"]:
            errors[str(r.get("error") or r.get("status"))] = errors.get(str(r.get("error") or r.get("status")), 0) + 1
    minute_counts: dict[int, int] = {}
    start_wall = min((r["t_start"] for r in records), default=time.time())
    for r in ok:
        minute_counts[int((r["t_start"] - start_wall) // 60)] = (
            minute_counts.get(int((r["t_start"] - start_wall) // 60), 0) + 1
        )
    summary = {
        "config": {
            "sessions": args.sessions,
            "target_rate": args.rate,
            "minutes": args.minutes,
            "followups": args.followups,
            "url": args.url,
        },
        "wall_s": round(wall, 1),
        "requests": len(records),
        "completed_ok": len(ok),
        "completed_per_s": round(len(ok) / wall, 3),
        "error_rate": round(1 - len(ok) / max(1, len(records)), 4),
        "errors": errors,
        "lanes": {lane: sum(r.get("lane") == lane for r in ok) for lane in ("cloud", "local")},
        "levels": {lv: sum(r.get("level") == lv for r in ok) for lv in ("OPEN", "CONFIDENTIAL", "SENSITIVE", "SECRET")},
        "e2e_ms": {
            "p50": pct([r["e2e_ms"] for r in ok], 0.5),
            "p95": pct([r["e2e_ms"] for r in ok], 0.95),
            "p99": pct([r["e2e_ms"] for r in ok], 0.99),
            "max": pct([r["e2e_ms"] for r in ok], 1.0),
        },
        "ttft_ms": {"p50": pct([r["ttft_ms"] for r in ok], 0.5), "p95": pct([r["ttft_ms"] for r in ok], 0.95)},
        "e2e_p95_by_turn": {
            t: pct([r["e2e_ms"] for r in ok if r["turn"] == t], 0.95) for t in range(1, args.followups + 2)
        },
        "max_schedule_lag_s": max((r["lag_s"] for r in records), default=0),
        "min_completed_per_minute": min(minute_counts.values()) if minute_counts else 0,
        "gateway_rss_mb_max": max((x["rss_mb"] for x in resources), default=None),
        "gateway_cpu_pct_mean": round(sum(x["cpu_pct"] for x in resources) / len(resources), 1) if resources else None,
    }
    (out_dir / "requests.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    (out_dir / "resources.jsonl").write_text("".join(json.dumps(x) + "\n" for x in resources))
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))
    print(f"written to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
