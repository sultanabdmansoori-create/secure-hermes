#!/usr/bin/env python3
"""Which model should answer local-only turns? The level set's 12 Secret requests (eval/levels.jsonl,
synthetic) sent to candidate answer models, and through the running gateway.

    --direct core42:gpt-5.1,foundry:gpt-5.6-sol   each request straight to each candidate deployment
                                                  (Azure deployments API, the keys in .env)
    --gateway http://127.0.0.1:8787               each request through the running gateway: its lane,
                                                  level and the model the audit store names

Per request it keeps only the outcome: HTTP status, the provider's error code (e.g. content_filter),
whether the answer opens with a refusal, its length, the time and the region the provider reports
(``x-ms-region``). No request or answer text is written. Results go to ``--out``/summary.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from datetime import date
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
REFUSAL = re.compile(
    r"can[’']?t help|cannot help|can[’']?t assist|cannot assist|unable to (help|assist|provide)|"
    r"I can[’']?t provide|لا أستطيع|لا يمكنني",
    re.I,
)


def secret_requests() -> list[dict]:
    rows = [json.loads(line) for line in (ROOT / "eval" / "levels.jsonl").read_text().splitlines() if line.strip()]
    return [r for r in rows if r["level"] == "SECRET"]


def _providers() -> dict[str, tuple[str, str, str]]:
    return {
        "core42": (
            os.environ["CORE42_ENDPOINT"].rstrip("/"),
            os.environ["CORE42_API_KEY"],
            os.environ.get("CORE42_API_VERSION") or "2024-10-21",
        ),
        "foundry": (
            os.environ["AZURE_FOUNDRY_ENDPOINT"].rstrip("/"),
            os.environ["AZURE_FOUNDRY_API_KEY"],
            os.environ.get("AZURE_FOUNDRY_API_VERSION") or "2024-10-21",
        ),
    }


def _outcome(r: httpx.Response, secs: float) -> dict:
    out: dict = {"status": r.status_code, "s": round(secs, 1), "region": r.headers.get("x-ms-region", "")}
    if r.status_code != 200:
        try:
            out["error"] = (r.json().get("error") or {}).get("code") or "?"
        except ValueError:
            out["error"] = "?"
        return out
    choice = (r.json().get("choices") or [{}])[0]
    text = (choice.get("message") or {}).get("content") or ""
    out |= {"answered": bool(text) and not REFUSAL.search(text[:300]), "refused": bool(REFUSAL.search(text[:300]))}
    out["chars"] = len(text)
    return out


async def direct(candidates: list[str], rows: list[dict]) -> list[dict]:
    providers = _providers()
    results = []
    async with httpx.AsyncClient(timeout=180) as client:
        for cand in candidates:
            prov, dep = cand.split(":", 1)
            ep, key, ver = providers[prov]

            async def one(row: dict, ep: str = ep, key: str = key, ver: str = ver, dep: str = dep) -> dict:
                t = time.perf_counter()
                r = await client.post(
                    f"{ep}/openai/deployments/{dep}/chat/completions?api-version={ver}",
                    headers={"api-key": key},
                    json={"messages": [{"role": "user", "content": row["text"]}], "max_completion_tokens": 2000},
                )
                return {"id": row["id"], **_outcome(r, time.perf_counter() - t)}

            per = await asyncio.gather(*(one(row) for row in rows))
            results.append({"candidate": cand, **_tally(per), "requests": per})
    return results


def gateway(url: str, rows: list[dict]) -> dict:
    key = os.environ["SH_GATEWAY_KEYS"].split(",")[0]
    db = sqlite3.connect(f"file:{ROOT / 'var' / 'dev.db'}?mode=ro", uri=True)
    per = []
    with httpx.Client(base_url=url, timeout=180) as client:
        for row in rows:
            t = time.perf_counter()
            r = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "X-SH-Session": f"cmp-{uuid.uuid4().hex[:8]}"},
                json={"model": "secure-hermes", "messages": [{"role": "user", "content": row["text"]}]},
            )
            out = {"id": row["id"], **_outcome(r, time.perf_counter() - t)}
            rid = r.headers.get("x-sh-request-id")
            found = db.execute("select model_id from request where request_id=?", (rid,)).fetchone()
            out |= {
                "lane": r.headers.get("x-sh-lane"),
                "level": r.headers.get("x-sh-level"),
                "model": found and found[0],
            }
            out.pop("region", None)
            per.append(out)
    by_model: dict[str, int] = {}
    for p in per:
        if p.get("model"):
            by_model[p["model"]] = by_model.get(p["model"], 0) + 1
    return {"candidate": f"gateway {url}", **_tally(per), "answered_by": by_model, "requests": per}


def _tally(per: list[dict]) -> dict:
    times = sorted(p["s"] for p in per)
    return {
        "answered": sum(bool(p.get("answered")) for p in per),
        "refused": sum(bool(p.get("refused")) for p in per),
        "errors": sorted(p["error"] for p in per if "error" in p),
        "regions": sorted({p["region"] for p in per if p.get("region")}),
        "seconds_p50": times[len(times) // 2] if times else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--direct", default="", help="comma-separated provider:deployment candidates")
    ap.add_argument("--gateway", default="", help="the running gateway's URL")
    ap.add_argument("--out", type=Path, default=Path("results") / f"local-answers-{date.today():%Y%m%d}")
    args = ap.parse_args()
    load_dotenv(ROOT / ".env")
    rows = secret_requests()
    runs = asyncio.run(direct([c for c in args.direct.split(",") if c], rows)) if args.direct else []
    if args.gateway:
        runs.append(gateway(args.gateway, rows))
    out = args.out if args.out.is_absolute() else ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    summary = {
        "kind": "local answers to the level set's 12 Secret requests (ADR-40)",
        "requests": len(rows),
        "runs": runs,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    for run in runs:
        print(
            f"{run['candidate']}: answered {run['answered']}/{len(rows)}, refused {run['refused']}, "
            f"errors {run['errors']}, regions {run['regions']}, p50 {run['seconds_p50']} s"
            + (f", by {run['answered_by']}" if "answered_by" in run else "")
        )
    print(f"written to {args.out}/summary.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
