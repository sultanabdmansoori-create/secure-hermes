#!/usr/bin/env python3
"""Evaluate the level decision (FR1, ADR-3, ADR-25) on a labelled set: eval/levels.jsonl.

48 synthetic requests, 6 per level per language (English, Arabic), labelled by the author against
the Abu Dhabi data classification definitions the classifier is given (local_model._SYSTEM).
Each request runs through the real pipeline up to the routing decision (``Gateway.prepare``:
markings, rule floors, the Core42 classifier with its log-prob distribution, ADR-25 escalation,
policy); nothing is sent to the cloud model. Reports:

* the confusion matrix (gold level x final level), overall and per language;
* recall on Confidential and above (the FR1 target: >= 99%): gold Confidential+ items whose final
  level is Confidential or higher;
* under-classification: final level below gold (the unsafe direction);
* false triggers: Open items masked or kept local (the costly but safe direction);
* lane accuracy: Secret items kept local, others sent to the cloud lane.

    python scripts/evaluate_levels.py [--data eval/levels.jsonl] [--out results/levels-<date>]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from secure_hermes.app import build_gateway  # noqa: E402
from secure_hermes.config import load_settings  # noqa: E402
from secure_hermes.gateway import GatewayError  # noqa: E402
from secure_hermes.levels import Level  # noqa: E402

LEVELS = [lv.name for lv in Level]


async def run_one(gw, item: dict, run_id: str) -> dict:
    session = f"lv-{run_id}-{item['id']}"
    t0 = time.perf_counter()
    try:
        turn = await gw.prepare({"messages": [{"role": "user", "content": item["text"]}]}, session, None)
    except GatewayError as exc:
        return {**item, "final": None, "lane": "blocked", "error": exc.code}
    rec = next(iter(gw.audit.session_requests(session)), {})
    return {
        "id": item["id"],
        "lang": item["lang"],
        "gold": item["level"],
        "final": turn.level.name,
        "lane": turn.lane,
        "reason": turn.reason,
        "level_source": rec.get("level_source"),
        "ms": round((time.perf_counter() - t0) * 1000),
    }


def confusion(rows: list[dict]) -> dict[str, dict[str, int]]:
    return {g: {f: sum(r["gold"] == g and r["final"] == f for r in rows) for f in LEVELS} for g in LEVELS}


def summarise(rows: list[dict]) -> dict:
    ok = [r for r in rows if r.get("final")]
    rank = {name: i for i, name in enumerate(LEVELS)}
    conf_plus = [r for r in ok if rank[r["gold"]] >= rank["CONFIDENTIAL"]]
    opens = [r for r in ok if r["gold"] == "OPEN"]
    return {
        "items": len(rows),
        "errors": len(rows) - len(ok),
        "exact": round(sum(r["final"] == r["gold"] for r in ok) / max(1, len(ok)), 4),
        "recall_confidential_plus": round(
            sum(rank[r["final"]] >= rank["CONFIDENTIAL"] for r in conf_plus) / max(1, len(conf_plus)), 4
        ),
        "under_classified": [r["id"] for r in ok if rank[r["final"]] < rank[r["gold"]]],
        "over_classified": [r["id"] for r in ok if rank[r["final"]] > rank[r["gold"]]],
        "open_false_triggers": [r["id"] for r in opens if r["final"] != "OPEN"],
        "secret_kept_local": f"{sum(r['lane'] == 'local' for r in ok if r['gold'] == 'SECRET')}"
        f"/{sum(r['gold'] == 'SECRET' for r in ok)}",
        "non_secret_on_cloud": f"{sum(r['lane'] == 'cloud' for r in ok if r['gold'] != 'SECRET')}"
        f"/{sum(r['gold'] != 'SECRET' for r in ok)}",
        "confusion_gold_by_final": confusion(ok),
        "p50_ms": sorted(r["ms"] for r in ok)[len(ok) // 2] if ok else None,
    }


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=ROOT / "eval" / "levels.jsonl")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    items = [json.loads(line) for line in args.data.open(encoding="utf-8") if line.strip()]
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = args.out or ROOT / "results" / f"levels-{run_id}"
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
        "classifier": (
            f"device:{gw.settings.device_model_name}"
            if gw.settings.local_lane == "device"
            else gw.settings.local_detect_deployment
        ),
        "all": summarise(rows),
        "by_lang": {lang: summarise([r for r in rows if r["lang"] == lang]) for lang in ("en", "ar")},
    }
    (out / "rows.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    await gw.egress.aclose()
    await gw.local.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
