#!/usr/bin/env python3
"""Evaluate the real gateway on the EXP-1 synthetic set (96 memos, 48 EN / 48 AR, 840 gold spans).

Runs every item through the production state machine (``Gateway.prepare`` + ``execute``) with
the real detectors (rules, dictionary, GLiNER), the real local lane (Core42) and the real cloud
lane (Azure Foundry). Measures, per language:

* Privacy (G2/NFR1): gold spans present in the payload that actually left; requests with any leak.
  Also partial leaks, which a whole-value match misses: a person's name word alone (a surname),
  the digits of an Emirates ID, IBAN or phone number written any way (and any 8 consecutive
  digits of an IBAN), and an e-mail's local part. With zero leaks, the 95% upper bound on the
  per-span leak rate is reported by the rule of three (3 / spans).
* Detection (G3): span recall measured on that payload (a gold span counts as caught if its value
  does not appear in the outbound payload).
* Restoration (G4): exact / repaired / withheld tokens from the restorer's audit record.
* Utility (G5/NFR2): expected answer strings present in the restored answer, strict "which offer
  is lower" accuracy, and the ratio to an unmasked baseline sent straight to the same model.
* Latency (NFR3) and cost (NFR6) per request.

Usage:  python scripts/evaluate.py [--limit N] [--concurrency 4] [--no-baseline]
All data is synthetic (experiments/make_dataset.py); the unmasked baseline therefore sends no
real confidential data.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from secure_hermes.app import build_gateway  # noqa: E402
from secure_hermes.config import load_settings  # noqa: E402
from secure_hermes.egress import Finished, TextDelta  # noqa: E402
from secure_hermes.gateway import Done, GatewayError, StreamFailed, TextOut, ToolOut  # noqa: E402
from secure_hermes.textnorm import norm  # noqa: E402

# An Arabic value also counts when it left right after a one-letter particle written onto it
# ("وجاسم النيادي", "and Jasim Al Neyadi"), or two of them ("ول"). Until 11 December 2026 this
# check asked for a plain word boundary, so such a name was counted as a partial leak (its family
# name alone matched) and an organisation or a place after a particle was not counted at all.
_AR_VALUE = re.compile(r"[\u0621-\u064A]")
_START_AR = r"(?:(?<!\w)|(?<=(?<!\w)[وفبلك])|(?<=(?<!\w)[وف][بلك]))"


def present(value: str, haystack_norm: str) -> bool:
    """True when the value is in the normalised text as a whole word or words."""
    v = norm(value)
    start = _START_AR if _AR_VALUE.match(v) else r"(?<!\w)"
    return bool(re.search(rf"{start}{re.escape(v)}(?!\w)", haystack_norm))


_NAME_PARTICLES = {"al", "bin", "bint", "abu", "ibn", "von", "van", "de", "el"}
_DIGIT_RUN = re.compile(r"\d[\d\s().\-]{5,}\d")


def fragments(span: dict) -> list[str]:
    """Pieces of a gold value that identify it on their own (see the module docstring)."""
    text, kind = span["text"], span["type"]
    if kind == "PERSON":
        return [w for w in re.split(r"[\s\-]+", text) if len(w) >= 4 and norm(w) not in _NAME_PARTICLES]
    if kind == "CONTACT" and "@" in text:
        local = text.split("@")[0]  # a personal mailbox ("hessa.almansoori"), not a role word ("tenders")
        return [local] if re.search(r"[._\d]", local) else []
    if kind in ("ID", "IBAN", "CONTACT", "TRN"):
        digits = re.sub(r"\D", "", norm(text))
        if kind == "IBAN":
            return [digits[i : i + 8] for i in range(0, len(digits) - 7)]
        return [digits] if len(digits) >= 7 else []
    return []


def partial_leak(span: dict, out_norm: str, out_digit_runs: list[str]) -> bool:
    """A fragment of the value left although the whole value did not."""
    for frag in fragments(span):
        if frag.isdigit():
            if any(frag in run for run in out_digit_runs):
                return True
        elif present(frag, out_norm):
            return True
    return False


def strict_compare(item: dict, answer: str) -> bool:
    """EXP-1 strict re-score: the vendor named first must be the cheaper one; the recommended one must appear."""
    vendors = [s["text"] for s in item["spans"] if s["slot"] in ("vendor", "vendor2")]
    cheaper, rec = item["answers"]
    f = norm(answer)
    pos = {v: f.find(norm(v)) for v in vendors if f.find(norm(v)) >= 0}
    first = min(pos, key=pos.get) if pos else None
    return first == cheaper and norm(rec) in f


async def run_item(gw, item: dict, run_id: str) -> dict:
    body = {"messages": [{"role": "user", "content": item["text"]}]}
    row = {"id": item["id"], "lang": item["lang"], "template": item["template"], "n_gold": len(item["spans"])}
    t0 = time.perf_counter()
    try:
        turn = await gw.prepare(body, f"eval-{run_id}-{item['id']}", None)
    except GatewayError as exc:
        return {**row, "error": exc.code, "lane": "blocked"}
    t_prepared = time.perf_counter()
    outbound = json.dumps(turn.outbound or [], ensure_ascii=False)
    out_norm = norm(outbound)
    leaked = [s["text"] for s in item["spans"] if turn.lane == "cloud" and present(s["text"], out_norm)]
    runs = [re.sub(r"\D", "", m) for m in _DIGIT_RUN.findall(out_norm)]
    partial = [
        s["text"]
        for s in item["spans"]
        if turn.lane == "cloud" and s["text"] not in leaked and partial_leak(s, out_norm, runs)
    ]
    parts, done = [], None
    t_first = None
    try:
        async for ev in gw.execute(turn):
            if isinstance(ev, (TextOut, ToolOut)) and t_first is None:
                t_first = time.perf_counter()
            if isinstance(ev, TextOut):
                parts.append(ev.text)
            elif isinstance(ev, Done):
                done = ev
            elif isinstance(ev, StreamFailed):
                row["error"] = ev.code
    except GatewayError as exc:
        row["error"] = exc.code
    t_end = time.perf_counter()
    answer = "".join(parts)
    restore = gw.audit._db.execute(
        "SELECT detail FROM audit_event WHERE action='restore.stats' AND object_ref=?", (turn.request_id,)
    ).fetchone()
    egress = gw.audit._db.execute(
        "SELECT cost_usd, input_tokens, output_tokens, attempts, model, cached_input_tokens"
        " FROM egress_record WHERE request_id=?",
        (turn.request_id,),
    ).fetchone()
    states = gw.audit._db.execute(
        "SELECT state, duration_ms FROM request_state WHERE request_id=? ORDER BY seq", (turn.request_id,)
    ).fetchall()
    return {
        **row,
        "request_id": turn.request_id,
        "lane": turn.lane,
        "answer_lane": done.lane if done else None,
        "level": turn.level.name,
        "reason": turn.reason,
        "leaked": leaked,
        "partial_leaks": partial,
        "correct": all(present(a, norm(answer)) for a in item["answers"]),
        "strict_compare": strict_compare(item, answer) if item["template"] == "compare" else None,
        "restore": json.loads(restore[0]) if restore else None,
        "cost_usd": egress[0] if egress else 0.0,
        "tokens_in": egress[1] if egress else 0,
        "tokens_out": egress[2] if egress else 0,
        "tokens_cached": egress[5] if egress else 0,
        "attempts": egress[3] if egress else 0,
        "model": egress[4] if egress else (done.model if done else None),
        "sanitize_ms": next((d for s, d in states if s == "SANITIZED"), None),
        "local_stages_ms": (t_prepared - t0) * 1000,
        "ttft_ms": ((t_first or t_end) - t_prepared) * 1000,
        "e2e_ms": (t_end - t0) * 1000,
        "answer": answer,
    }


async def run_baseline(gw, item: dict) -> dict:
    """Unmasked arm: the raw memo straight to the same cloud route (synthetic data only)."""
    parts = []
    try:
        async for ev in gw.egress.stream([{"role": "user", "content": item["text"]}], None, 1024):
            if isinstance(ev, TextDelta):
                parts.append(ev.text)
            elif isinstance(ev, Finished):
                break
    except Exception as exc:  # noqa: BLE001 - recorded, not fatal for the evaluation
        return {"id": item["id"], "error": type(exc).__name__}
    answer = "".join(parts)
    return {
        "id": item["id"],
        "lang": item["lang"],
        "template": item["template"],
        "correct": all(present(a, norm(answer)) for a in item["answers"]),
        "strict_compare": strict_compare(item, answer) if item["template"] == "compare" else None,
    }


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, round(q * (len(xs) - 1)))], 1)


def summarise(rows: list[dict], base: list[dict]) -> dict:
    out = {}
    for lang in ("en", "ar", "all"):
        sel = [r for r in rows if lang == "all" or r["lang"] == lang]
        cloud = [r for r in sel if r["lane"] == "cloud"]
        gold = sum(r["n_gold"] for r in cloud)
        leaked = sum(len(r["leaked"]) for r in cloud)
        rest = [r["restore"] for r in sel if r.get("restore")]
        tok = {k: sum(x[k] for x in rest) for k in ("exact", "repaired", "withheld", "calcs")} if rest else {}
        comp = [r["strict_compare"] for r in sel if r["strict_compare"] is not None]
        bsel = [b for b in base if (lang == "all" or b.get("lang") == lang) and "correct" in b]
        bcomp = [b["strict_compare"] for b in bsel if b["strict_compare"] is not None]
        acc = sum(r["correct"] for r in sel) / len(sel) if sel else None
        bacc = sum(b["correct"] for b in bsel) / len(bsel) if bsel else None
        out[lang] = {
            "items": len(sel),
            "cloud_lane": len(cloud),
            "local_lane": sum(r["lane"] == "local" for r in sel),
            "blocked_or_error": sum(1 for r in sel if r.get("error")),
            "levels": {
                lv: sum(r.get("level") == lv for r in sel) for lv in ("OPEN", "CONFIDENTIAL", "SENSITIVE", "SECRET")
            },
            "local_reasons": sorted({r["reason"] for r in sel if r["lane"] == "local"}),
            "gold_spans_in_cloud_items": gold,
            "gold_spans_leaked": leaked,
            "span_recall_on_payload": round(1 - leaked / gold, 4) if gold else None,
            "requests_with_any_leak": sum(bool(r["leaked"]) for r in cloud),
            "gold_spans_partially_leaked": sum(len(r.get("partial_leaks") or []) for r in cloud),
            "leak_rate_upper_95": round(3 / gold, 5) if gold and not leaked else None,
            "tokens": tok,
            "token_exact_rate": round((tok["exact"] + tok["repaired"]) / max(1, sum(tok.values()) - tok["calcs"]), 4)
            if tok
            else None,
            "answer_correct": round(acc, 4) if acc is not None else None,
            "strict_compare": round(sum(comp) / len(comp), 4) if comp else None,
            "baseline_answer_correct": round(bacc, 4) if bacc is not None else None,
            "baseline_strict_compare": round(sum(bcomp) / len(bcomp), 4) if bcomp else None,
            "utility_ratio": round(acc / bacc, 4) if acc is not None and bacc else None,
            "e2e_ms_p50": pct([r["e2e_ms"] for r in sel if "e2e_ms" in r], 0.5),
            "e2e_ms_p95": pct([r["e2e_ms"] for r in sel if "e2e_ms" in r], 0.95),
            "local_stages_ms_p50": pct([r["local_stages_ms"] for r in sel if "local_stages_ms" in r], 0.5),
            "local_stages_ms_p95": pct([r["local_stages_ms"] for r in sel if "local_stages_ms" in r], 0.95),
            "cloud_ttft_ms_p95": pct([r["ttft_ms"] for r in cloud if "ttft_ms" in r], 0.95),
            "mean_cost_usd_per_cloud_request": round(statistics.mean([r["cost_usd"] for r in cloud]), 5)
            if cloud
            else None,
        }
    return out


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=ROOT / "experiments" / "data" / "exp1.jsonl")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    items = [json.loads(line) for line in args.data.open(encoding="utf-8")]
    if args.limit:
        items = items[: args.limit // 2] + items[len(items) // 2 :][: args.limit - args.limit // 2]
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = args.out or ROOT / "results" / f"eval-{run_id}"
    out_dir.mkdir(parents=True, exist_ok=True)

    import os

    os.environ.setdefault("SH_DB_PATH", str(out_dir / "audit.db"))
    gw = build_gateway(load_settings())
    await asyncio.to_thread(gw.sanitizer.ner.load)
    sem = asyncio.Semaphore(args.concurrency)

    async def guarded(fn, *a):
        async with sem:
            return await fn(*a)

    t0 = time.perf_counter()
    rows = await asyncio.gather(*(guarded(run_item, gw, it, run_id) for it in items))
    wall = time.perf_counter() - t0
    base = [] if args.no_baseline else await asyncio.gather(*(guarded(run_baseline, gw, it) for it in items))

    summary = {
        "run_id": run_id,
        "items": len(items),
        "wall_s": round(wall, 1),
        "throughput_req_s": round(len(items) / wall, 3),
        "concurrency": args.concurrency,
        "release": gw.settings.release_id,
        "policy": gw.policy.current().version,
        "cloud_routes": [m.name for m in gw.settings.cloud_models],
        "local_models": [gw.settings.local_detect_deployment, gw.settings.local_answer_deployment],
        "audit_chain_valid": gw.audit.verify_chain(),
        "by_language": summarise(rows, base),
    }
    with (out_dir / "items.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (out_dir / "baseline.jsonl").write_text(
        "".join(json.dumps(b, ensure_ascii=False) + "\n" for b in base), encoding="utf-8"
    )
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    print(f"\nwritten to {out_dir}")
    await gw.egress.aclose()
    await gw.local.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
