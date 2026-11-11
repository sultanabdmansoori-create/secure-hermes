#!/usr/bin/env python3
"""Span precision (over-masking) on the EXP-1 set: how many of the values the gateway masks are
sensitive (gold) spans, and what else it masks.

Each item runs through the real pipeline up to the routing decision (``Gateway.prepare``: rules,
dictionaries, GLiNER, the Core42 classifier's residual spans, masking), in its own session;
nothing is sent to the cloud model. Every value the session vault then holds was masked in the
payload. A masked value is a true positive when it matches a gold span of the item (equal, or one
contains the other, after normalisation); otherwise it is over-masking. Reports precision overall,
per language and per span type, the most frequent over-masked values, and recall on the same
definition (gold spans matched by some masked value) as a cross-check of EVALUATION §2.

    python scripts/evaluate_precision.py [--data experiments/data/exp1.jsonl] [--out results/precision-<date>]
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from secure_hermes.app import build_gateway  # noqa: E402
from secure_hermes.config import load_settings  # noqa: E402
from secure_hermes.gateway import GatewayError  # noqa: E402
from secure_hermes.textnorm import norm  # noqa: E402


def matches(value: str, gold: str) -> bool:
    v, g = norm(value), norm(gold)
    return bool(v) and bool(g) and (v == g or v in g or g in v)


async def run_one(gw, item: dict, run_id: str) -> dict:
    session = f"pr-{run_id}-{item['id']}"
    try:
        turn = await gw.prepare({"messages": [{"role": "user", "content": item["text"]}]}, session, None)
    except GatewayError as exc:
        return {"id": item["id"], "lang": item["lang"], "error": exc.code}
    vault = gw.vaults.get(session)
    masked = [(ty, orig) for _, ty, orig in vault.items()] if vault else []
    gold = [(s["type"], s["text"]) for s in item["spans"]]
    tp = [(ty, v) for ty, v in masked if any(matches(v, g) for _, g in gold)]
    fp = [(ty, v) for ty, v in masked if not any(matches(v, g) for _, g in gold)]
    found = [g for g in gold if any(matches(v, g[1]) for _, v in masked)]
    return {
        "id": item["id"],
        "lang": item["lang"],
        "lane": turn.lane,
        "level": turn.level.name,
        "masked": len(masked),
        "tp": len(tp),
        "fp": fp,
        "gold": len(gold),
        "gold_found": len(found),
    }


def summarise(rows: list[dict]) -> dict:
    ok = [r for r in rows if "masked" in r]
    masked = sum(r["masked"] for r in ok)
    tp = sum(r["tp"] for r in ok)
    fps = [tuple(x) for r in ok for x in r["fp"]]
    return {
        "items": len(rows),
        "errors": len(rows) - len(ok),
        "local_lane": sum(r["lane"] == "local" for r in ok),
        "masked_values": masked,
        "true_positives": tp,
        "over_masked": len(fps),
        "precision": round(tp / masked, 4) if masked else None,
        "items_with_over_masking": sum(bool(r["fp"]) for r in ok),
        "gold_spans": sum(r["gold"] for r in ok),
        "gold_found": sum(r["gold_found"] for r in ok),
        "over_masked_by_type": dict(collections.Counter(ty for ty, _ in fps).most_common()),
        "most_frequent_over_masked": [f"{ty}: {v}" for (ty, v), _ in collections.Counter(fps).most_common(15)],
    }


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=ROOT / "experiments" / "data" / "exp1.jsonl")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    items = [json.loads(line) for line in args.data.open(encoding="utf-8") if line.strip()]
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = args.out or ROOT / "results" / f"precision-{run_id}"
    out.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("SH_DB_PATH", str(out / "audit.db"))
    gw = build_gateway(load_settings())
    await asyncio.to_thread(gw.sanitizer.ner.load)
    sem = asyncio.Semaphore(args.concurrency)

    async def guarded(it):
        async with sem:
            return await run_one(gw, it, run_id)

    rows = await asyncio.gather(*(guarded(it) for it in items))
    summary = {
        "run_id": run_id,
        "data": str(args.data.relative_to(ROOT)),
        "policy": gw.policy.current().version,
        "all": summarise(rows),
        "by_lang": {lg: summarise([r for r in rows if r["lang"] == lg]) for lg in ("en", "ar")},
    }
    (out / "rows.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    await gw.egress.aclose()
    await gw.local.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
