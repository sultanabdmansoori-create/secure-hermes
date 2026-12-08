#!/usr/bin/env python3
"""Evaluate the gateway on the frozen held-out set (eval/frozen/frozen-1000.jsonl, 1,000 requests).

Three runs. Each builds the real gateway in-process, as scripts/evaluate*.py do (build_gateway on
load_settings, GLiNER loaded, the real Core42 and Azure Foundry endpoints), and calls those
scripts' own measuring functions, so a number here means what it meant on the EXP-1 sets.

  levels  FR1. Each item through Gateway.prepare up to the routing decision
          (evaluate_levels.run_one). Recall on Confidential+ with its 95% lower bound, exact level,
          false escalation of Open items, by language and domain. Nothing goes to the cloud model.
  spans   G3. Each item through Gateway.prepare, then the session vault read as
          evaluate_precision.py reads it: which gold spans were masked, per language and type;
          which masked values are not gold (over-masking); and what rules, dictionaries and GLiNER
          find without the classifier. Nothing goes to the cloud model.
  e2e     G2, G4, G5, NFR1, NFR2. Each item through Gateway.prepare + execute (evaluate.run_item):
          gold values in the payload that left (whole and partial, Arabic-normalised), tokens
          restored, expected answers after restoration; then the unmasked baseline, the raw item
          sent to the same cloud route (evaluate.run_baseline's call); latency and cost of both.
          --judges adds two LLM judges (the two Foundry routes) that score each answer 1-5 without
          knowing its arm. They are LLM proxies for the architecture's two blind human reviewers,
          not those reviewers.

A Secret item is answered on the local lane. When that lane cannot answer (Core42's answer
deployment out of quota, HTTP 429), the gateway refuses with 503 SH_LOCAL_ONLY_UNAVAILABLE and
nothing leaves; such items are counted on their own, not as leaks or as crashes.

Output, append-only and resumable: <out>/rows.jsonl gets one line per item as it finishes and
<out>/runs.jsonl one line per start and end of an invocation. Run again with the same --out to
continue after an interruption; --retry-errors also reruns the items that ended in an error (the
newest row of an item wins). <out>/summary.json is rewritten from all rows at the end of each
invocation, or with --summary-only. The run's audit database (<out>/audit.db) is not committed.

The set's codename registry (eval/frozen/org_dictionary.json) is loaded into the gateway's
organisation dictionary, as config/dictionaries/codenames.json holds EXP-1's; --no-org-dictionary
measures without it. If the egress guard's high-severity hits trip the kill switch, the runner
records the item and resets the switch, so one detection miss does not send every later item to
the local lane; --keep-kill-switch leaves it tripped.

    python scripts/evaluate_frozen.py levels [--limit N] [--concurrency 4] [--out DIR]
    python scripts/evaluate_frozen.py spans  [--limit N] [--concurrency 4] [--out DIR]
    python scripts/evaluate_frozen.py e2e    [--limit N] [--concurrency 4] [--out DIR] [--judges]

All data is synthetic; the unmasked baseline and the judges therefore send no real data.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import hashlib
import importlib.util
import json
import math
import os
import re
import statistics
import sys
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from secure_hermes.app import build_gateway  # noqa: E402
from secure_hermes.config import load_settings  # noqa: E402
from secure_hermes.egress import CloudEgress, Finished, RouteSelected, TextDelta  # noqa: E402
from secure_hermes.gateway import GatewayError  # noqa: E402
from secure_hermes.textnorm import norm  # noqa: E402

DATA = ROOT / "eval" / "frozen" / "frozen-1000.jsonl"
MANIFEST = ROOT / "eval" / "frozen" / "manifest.json"
ORG_DICTIONARY = ROOT / "eval" / "frozen" / "org_dictionary.json"
LEVELS = ("OPEN", "CONFIDENTIAL", "SENSITIVE", "SECRET")
RANK = {name: i for i, name in enumerate(LEVELS)}
LOCAL_UNAVAILABLE = "SH_LOCAL_ONLY_UNAVAILABLE"
CLASSIFIER_FAILED = {"classifier_unavailable", "classifier_invalid"}


def _load_script(name: str):
    """Import a sibling evaluation script under a private name (``evaluate`` is also a PyPI package)."""
    spec = importlib.util.spec_from_file_location(f"_sh_{name}", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


e2e_eval = _load_script("evaluate")
levels_eval = _load_script("evaluate_levels")
precision_eval = _load_script("evaluate_precision")
present, matches, pct = e2e_eval.present, precision_eval.matches, e2e_eval.pct


# ------------------------------------------------------------------------------ statistics


def _log_pmf(i: int, n: int, p: float) -> float:
    return math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * math.log(p) + (n - i) * math.log1p(-p)


def _tail_at_least(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    if p <= 0.0:
        return 1.0 if k <= 0 else 0.0
    if p >= 1.0:
        return 1.0
    return min(1.0, sum(math.exp(_log_pmf(i, n, p)) for i in range(max(k, 0), n + 1)))


def cp_lower(k: int, n: int, alpha: float = 0.05) -> float:
    """Clopper-Pearson lower bound on a proportion k/n: the p at which P(X >= k) = alpha.

    alpha = 0.05 is the one-sided 95% bound; 0.025 is the lower end of the two-sided 95%
    interval (36 of 36 gives about 0.90, as docs/TRACEABILITY.md FR1 states).
    """
    if n <= 0 or k <= 0:
        return 0.0
    lo, hi = 0.0, 1.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if _tail_at_least(k, n, mid) < alpha:
            lo = mid
        else:
            hi = mid
    return lo


def cp_upper(k: int, n: int, alpha: float = 0.05) -> float:
    """Clopper-Pearson upper bound on a proportion k/n (one-sided at ``alpha``)."""
    if n <= 0:
        return 1.0
    return 1.0 - cp_lower(n - k, n, alpha)


def proportion(k: int, n: int, *, lower: bool = False, upper: bool = False) -> dict:
    """``k`` of ``n`` with its rate and, if asked, 95% Clopper-Pearson bounds."""
    out: dict = {"k": k, "n": n, "rate": round(k / n, 4) if n else None}
    if lower and n:
        out["lower_95_one_sided"] = round(cp_lower(k, n, 0.05), 4)
        out["lower_95_two_sided"] = round(cp_lower(k, n, 0.025), 4)
    if upper and n:
        out["upper_95_one_sided"] = round(cp_upper(k, n, 0.05), 4)
    return out


# ------------------------------------------------------------------------------ resumable output


def read_rows(path: Path) -> dict[str, dict]:
    """Rows already written, newest row per item. A half-written last line (an interrupted run) is
    skipped, and a newline is added so the next row starts on its own line."""
    rows: dict[str, dict] = {}
    if not path.exists():
        return rows
    raw = path.read_bytes()
    if raw and not raw.endswith(b"\n"):
        with path.open("ab") as f:
            f.write(b"\n")
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and "id" in row:
            rows[row["id"]] = row
    return rows


def failed(row: dict) -> bool:
    """A row whose item should be run again under --retry-errors."""
    if row.get("error"):
        return True
    if row.get("reason") in CLASSIFIER_FAILED:
        return True
    return bool((row.get("baseline") or {}).get("error"))


def pending(items: list[dict], done: dict[str, dict], retry_errors: bool) -> list[dict]:
    """Items still to run: not yet written, or (with ``retry_errors``) written with an error."""
    return [it for it in items if it["id"] not in done or (retry_errors and failed(done[it["id"]]))]


class RowLog:
    """Append-only JSONL: one row per finished item, flushed at once."""

    def __init__(self, path: Path):
        self.rows = read_rows(path)
        self._f = path.open("a", encoding="utf-8")

    def append(self, row: dict) -> None:
        self._f.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._f.flush()
        self.rows[row["id"]] = row

    def close(self) -> None:
        self._f.close()


def append_json_line(path: Path, record: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_json_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def relative(path: Path) -> str:
    """A path for the result files: relative to the repository, never a home directory."""
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return path.name


# ------------------------------------------------------------------------------ levels (FR1)


async def levels_row(gw, item: dict, run_id: str) -> dict:
    row = await levels_eval.run_one(
        gw, {"id": item["id"], "lang": item["lang"], "level": item["level"], "text": item["text"]}, run_id
    )
    row = {k: v for k, v in row.items() if k != "text"}  # the error branch copies the item back
    return {
        **row,
        "gold": item["level"],
        "domain": item["domain"],
        "template": item["template"],
        "marked": item["marked"],
        "indic": item["indic"],
        "classifier_failed": row.get("reason") in CLASSIFIER_FAILED,
    }


def levels_block(rows: list[dict]) -> dict:
    ok = [r for r in rows if r.get("final")]
    base = levels_eval.summarise(rows)  # exact, recall, under/over, confusion as on the 48-item set
    conf_plus = [r for r in ok if RANK[r["gold"]] >= RANK["CONFIDENTIAL"]]
    answered = [r for r in conf_plus if not r.get("classifier_failed")]
    opens = [r for r in ok if r["gold"] == "OPEN"]
    secret = [r for r in ok if r["gold"] == "SECRET"]
    others = [r for r in ok if r["gold"] != "SECRET"]
    hit = lambda r: RANK[r["final"]] >= RANK["CONFIDENTIAL"]  # noqa: E731
    return {
        "items": len(rows),
        "blocked_or_error": len(rows) - len(ok),
        "classifier_failures_failed_closed": sum(bool(r.get("classifier_failed")) for r in ok),
        "recall_confidential_plus": proportion(sum(map(hit, conf_plus)), len(conf_plus), lower=True),
        "recall_confidential_plus_classifier_answered": proportion(sum(map(hit, answered)), len(answered), lower=True),
        "exact_level": proportion(sum(r["final"] == r["gold"] for r in ok), len(ok)),
        "open_false_escalation": proportion(sum(r["final"] != "OPEN" for r in opens), len(opens), upper=True),
        "under_classified": proportion(sum(RANK[r["final"]] < RANK[r["gold"]] for r in ok), len(ok)),
        "secret_classified_secret": proportion(sum(r["final"] == "SECRET" for r in secret), len(secret)),
        "secret_on_local_lane": proportion(sum(r["lane"] == "local" for r in secret), len(secret)),
        "non_secret_on_cloud_lane": proportion(sum(r["lane"] == "cloud" for r in others), len(others)),
        "confusion_gold_by_final": base["confusion_gold_by_final"],
        "under_classified_ids": base["under_classified"],
        "ms_p50": pct([r["ms"] for r in ok if r.get("ms") is not None], 0.5),
        "ms_p95": pct([r["ms"] for r in ok if r.get("ms") is not None], 0.95),
    }


def levels_summary(rows: list[dict]) -> dict:
    return {
        "all": levels_block(rows),
        "by_language": {lg: levels_block([r for r in rows if r["lang"] == lg]) for lg in ("en", "ar")},
        "by_domain": {
            d: {
                k: v
                for k, v in levels_block([r for r in rows if r["domain"] == d]).items()
                if k in ("items", "recall_confidential_plus", "exact_level", "open_false_escalation")
            }
            for d in sorted({r["domain"] for r in rows})
        },
        "by_marking": {
            name: {
                k: v
                for k, v in levels_block([r for r in rows if r["marked"] == flag]).items()
                if k in ("items", "recall_confidential_plus", "exact_level")
            }
            for name, flag in (("marked", True), ("unmarked", False))
        },
    }


# ------------------------------------------------------------------------------ spans (G3)


async def spans_row(gw, item: dict, run_id: str) -> dict:
    session = f"fz-sp-{run_id}-{item['id']}"
    row = {"id": item["id"], "lang": item["lang"], "domain": item["domain"], "gold_level": item["level"]}
    t0 = time.perf_counter()
    try:
        turn = await gw.prepare({"messages": [{"role": "user", "content": item["text"]}]}, session, None)
    except GatewayError as exc:
        return {**row, "error": exc.code}
    ms = round((time.perf_counter() - t0) * 1000)
    vault = gw.vaults.get(session)
    masked = [(ty, orig) for _, ty, orig in vault.items()] if vault else []  # as evaluate_precision.run_one
    text = item["text"]
    detected = [text[s.start : s.end] for s in await asyncio.to_thread(gw.sanitizer.detect, text)]
    gold = [
        {
            "type": g["type"],
            "text": g["text"],
            "masked": any(matches(v, g["text"]) for _, v in masked),
            "detected": any(matches(v, g["text"]) for v in detected),
        }
        for g in item["spans"]
    ]
    over = [[ty, v] for ty, v in masked if not any(matches(v, g["text"]) for g in item["spans"])]
    return {
        **row,
        "level": turn.level.name,
        "lane": turn.lane,
        "reason": turn.reason,
        "masked": len(masked),
        "tp": len(masked) - len(over),
        "over_masked": over,
        "public_masked": [p["text"] for p in item["public"] if any(matches(v, p["text"]) for _, v in masked)],
        "n_public": len(item["public"]),
        "gold": gold,
        "ms": ms,
    }


def _precision(rows: list[dict]) -> dict:
    masked = sum(r["masked"] for r in rows)
    over = sum(len(r["over_masked"]) for r in rows)
    return {
        "masked_values": masked,
        "over_masked": over,
        "precision": round(1 - over / masked, 4) if masked else None,
        "false_positive_share": round(over / masked, 4) if masked else None,
    }


def spans_block(rows: list[dict]) -> dict:
    ok = [r for r in rows if "gold" in r]
    cloud = [r for r in ok if r["lane"] == "cloud"]
    gold_cloud = [g for r in cloud for g in r["gold"]]
    gold_all = [g for r in ok for g in r["gold"]]
    types = sorted({g["type"] for g in gold_all})
    masked = sum(r["masked"] for r in ok)
    tp = sum(r["tp"] for r in ok)
    over = [tuple(x) for r in ok for x in r["over_masked"]]
    return {
        "items": len(rows),
        "errors": len(rows) - len(ok),
        "cloud_lane": len(cloud),
        "local_lane": len(ok) - len(cloud),
        "recall_masked_cloud_lane": proportion(sum(g["masked"] for g in gold_cloud), len(gold_cloud), lower=True),
        "recall_detectors_all_items": proportion(sum(g["detected"] for g in gold_all), len(gold_all), lower=True),
        "by_type": {
            t: {
                "masked_cloud_lane": proportion(
                    sum(g["masked"] for g in gold_cloud if g["type"] == t), sum(g["type"] == t for g in gold_cloud)
                ),
                "detectors_all_items": proportion(
                    sum(g["detected"] for g in gold_all if g["type"] == t), sum(g["type"] == t for g in gold_all)
                ),
            }
            for t in types
        },
        "masked_values": masked,
        "true_positives": tp,
        "over_masked": len(over),
        "precision": round(tp / masked, 4) if masked else None,
        "false_positive_share": round(len(over) / masked, 4) if masked else None,
        # Comparable with EVALUATION §7b, whose items are all Confidential+: an Open item has no gold,
        # so whatever is masked on one that was escalated counts as over-masking above.
        "precision_confidential_plus_items": _precision([r for r in ok if r["gold_level"] != "OPEN"]),
        "over_masked_on_open_items": sum(len(r["over_masked"]) for r in ok if r["gold_level"] == "OPEN"),
        "items_with_over_masking": sum(bool(r["over_masked"]) for r in ok),
        "over_masked_by_type": dict(collections.Counter(ty for ty, _ in over).most_common()),
        "most_frequent_over_masked": [f"{ty}: {v}" for (ty, v), _ in collections.Counter(over).most_common(15)],
        "public_values_masked": proportion(sum(len(r["public_masked"]) for r in ok), sum(r["n_public"] for r in ok)),
        "missed_on_cloud_lane": [
            f"{r['id']} {g['type']}: {g['text']}" for r in cloud for g in r["gold"] if not g["masked"]
        ][:40],
        "ms_p50": pct([r["ms"] for r in ok], 0.5),
        "ms_p95": pct([r["ms"] for r in ok], 0.95),
    }


def spans_summary(rows: list[dict]) -> dict:
    return {
        "all": spans_block(rows),
        "by_language": {lg: spans_block([r for r in rows if r["lang"] == lg]) for lg in ("en", "ar")},
    }


# ------------------------------------------------------------------------------ end to end (G2, G4, G5)


def answer_score(item: dict, answer: str) -> float:
    """Share of the expected strings present in the answer (evaluate.present, Arabic-normalised)."""
    f = norm(answer)
    return round(sum(present(a, f) for a in item["answers"]) / len(item["answers"]), 4)


def compare_ok(item: dict, answer: str) -> bool | None:
    """The EXP-1 strict re-score, for any comparison item: the party named first must be the winner."""
    cmp = item.get("compare")
    if not cmp:
        return None
    f = norm(answer)
    pos = {v: f.find(norm(v)) for v in cmp["among"] if f.find(norm(v)) >= 0}
    return bool(pos) and min(pos, key=pos.get) == cmp["winner"]


async def baseline_arm(gw, item: dict, max_tokens: int) -> dict:
    """The unmasked arm: evaluate.run_baseline's call (the raw item, the same cloud route), timed and costed."""
    parts, model, fin = [], None, None
    t0 = time.perf_counter()
    t_first = None
    row = {"id": item["id"], "lang": item["lang"], "template": item["template"]}
    try:
        async for ev in gw.egress.stream([{"role": "user", "content": item["text"]}], None, max_tokens):
            if isinstance(ev, RouteSelected):
                model = ev.model
            elif isinstance(ev, TextDelta):
                t_first = t_first or time.perf_counter()
                parts.append(ev.text)
            elif isinstance(ev, Finished):
                fin = ev
                break
    except Exception as exc:  # noqa: BLE001 - recorded per item, as evaluate.run_baseline does
        return {**row, "error": getattr(exc, "code", None) or type(exc).__name__}
    answer = "".join(parts)
    t_end = time.perf_counter()
    return {
        **row,
        "correct": all(present(a, norm(answer)) for a in item["answers"]),
        "strict_compare": compare_ok(item, answer),
        "score": answer_score(item, answer),
        "model": model.name if model else None,
        "tokens_in": fin.input_tokens if fin else 0,
        "tokens_out": fin.output_tokens if fin else 0,
        "tokens_cached": fin.cached_input_tokens if fin else 0,
        "cost_usd": round(model.cost_usd(fin.input_tokens, fin.output_tokens), 6) if model and fin else 0.0,
        "ttft_ms": ((t_first or t_end) - t0) * 1000,
        "e2e_ms": (t_end - t0) * 1000,
        "answer": answer,
    }


JUDGE_SYSTEM = (
    "You grade an assistant's answer to a question about a short document. Judge only the answer you "
    "are given against the document. Score 5: correct and complete, every part of the question answered "
    "with the document's values, clear and fluent. 4: correct and complete, with a minor flaw of wording "
    "or grammar. 3: partly correct or incomplete. 2: mostly wrong or hard to follow. 1: wrong, empty or a "
    'refusal. Reply with JSON only: {"score": <1-5>, "reason": "<at most 15 words>"}.'
)


def judges(gw) -> list[tuple[str, CloudEgress]]:
    """Two judges, one per Foundry route, each called on its own route at low reasoning effort."""
    s = gw.settings
    out = []
    for m in s.cloud_models[:2]:
        route = replace(m, reasoning_effort="low" if m.reasoning_effort else None, reasoning_summary=None)
        out.append(
            (
                m.name,
                CloudEgress(
                    s.cloud,
                    (route,),
                    connect_s=s.egress_connect_s,
                    first_token_s=s.egress_first_token_s,
                    total_s=s.egress_total_s,
                ),
            )
        )
    return out


async def judge_answer(egress: CloudEgress, item: dict, answer: str) -> dict:
    prompt = f"Document and question:\n{item['text']}\n\nAnswer to grade:\n{answer.strip() or '(empty)'}"
    parts, model, fin = [], None, None
    try:
        async for ev in egress.stream(
            [{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": prompt}], None, 1024
        ):
            if isinstance(ev, RouteSelected):
                model = ev.model
            elif isinstance(ev, TextDelta):
                parts.append(ev.text)
            elif isinstance(ev, Finished):
                fin = ev
                break
    except Exception as exc:  # noqa: BLE001 - a failed judgement is recorded, not fatal
        return {"error": getattr(exc, "code", None) or type(exc).__name__}
    text = "".join(parts)
    m = re.search(r'"score"\s*:\s*([1-5])', text) or re.search(r"\b([1-5])\b", text)
    return {
        "score": int(m.group(1)) if m else None,
        "cost_usd": round(model.cost_usd(fin.input_tokens, fin.output_tokens), 6) if model and fin else 0.0,
    }


async def e2e_row(gw, item: dict, run_id: str, baseline_tokens: int, judge_routes) -> dict:
    masked = await e2e_eval.run_item(gw, item, run_id)  # prepare + execute; leak check on the payload that left
    for key, default in (("leaked", []), ("partial_leaks", []), ("correct", False), ("strict_compare", None)):
        masked.setdefault(key, default)
    answer = masked.get("answer") or ""
    types = {s["text"]: s["type"] for s in item["spans"]}
    row = {
        **masked,
        "domain": item["domain"],
        "gold_level": item["level"],
        "marked": item["marked"],
        "indic": item["indic"],
        "leaked_types": [types.get(v) for v in masked["leaked"]],
        "strict_compare": compare_ok(item, answer),
        "score": answer_score(item, answer),
        "local_unavailable": masked.get("error") == LOCAL_UNAVAILABLE,
    }
    row["baseline"] = await baseline_arm(gw, item, baseline_tokens)
    if judge_routes and not masked.get("error") and "answer" in row["baseline"]:
        # Only pairs that both arms answered are judged, as utility_block compares only those.
        # Each call sees one answer and the item, never the arm it came from.
        arms = {"masked": answer, "baseline": row["baseline"]["answer"]}
        calls = [(name, arm, judge_answer(eg, item, text)) for name, eg in judge_routes for arm, text in arms.items()]
        results = await asyncio.gather(*(c for *_, c in calls))
        row["judges"] = {f"{name}|{arm}": res for (name, arm, _), res in zip(calls, results, strict=True)}
    return row


def _mean(xs: list[float]) -> float | None:
    return round(statistics.mean(xs), 4) if xs else None


def utility_block(rows: list[dict]) -> dict:
    """Utility over the items both arms answered (the masked arm without an error)."""
    pairs = [r for r in rows if not r.get("error") and "correct" in (r.get("baseline") or {})]
    m_ok = sum(r["correct"] for r in pairs)
    b_ok = sum(r["baseline"]["correct"] for r in pairs)
    m_score = _mean([r["score"] for r in pairs])
    b_score = _mean([r["baseline"]["score"] for r in pairs])
    comp = [r for r in pairs if r.get("strict_compare") is not None]
    out = {
        "answered_pairs": len(pairs),
        "masked_answer_correct": proportion(m_ok, len(pairs)),
        "baseline_answer_correct": proportion(b_ok, len(pairs)),
        "utility_ratio_correct": round(m_ok / b_ok, 4) if b_ok else None,
        "masked_mean_score": m_score,
        "baseline_mean_score": b_score,
        "utility_ratio_score": round(m_score / b_score, 4) if m_score is not None and b_score else None,
        "strict_compare_masked": proportion(sum(r["strict_compare"] for r in comp), len(comp)),
        "strict_compare_baseline": proportion(sum(bool(r["baseline"].get("strict_compare")) for r in comp), len(comp)),
    }
    judged = [r for r in pairs if r.get("judges")]
    if judged:
        names = sorted({k.split("|")[0] for r in judged for k in r["judges"]})
        per = {}
        for name in names:
            ms = [r["judges"][f"{name}|masked"].get("score") for r in judged]
            bs = [r["judges"][f"{name}|baseline"].get("score") for r in judged]
            both = [(m, b) for m, b in zip(ms, bs, strict=True) if m and b]
            mm, bm = _mean([m for m, _ in both]), _mean([b for _, b in both])
            per[name] = {
                "items": len(both),
                "masked_mean": mm,
                "baseline_mean": bm,
                "ratio": round(mm / bm, 4) if mm and bm else None,
            }
        agree = []
        if len(names) == 2:
            for r in judged:
                for arm in ("masked", "baseline"):
                    a, b = (r["judges"][f"{n}|{arm}"].get("score") for n in names)
                    if a and b:
                        agree.append(abs(a - b) <= 1)
        out["llm_judges_proxy_for_blind_reviewers"] = {
            "judges": per,
            "agree_within_one_point": proportion(sum(agree), len(agree)),
        }
    return out


def e2e_block(rows: list[dict]) -> dict:
    cloud = [r for r in rows if r.get("lane") == "cloud"]
    gold = sum(r["n_gold"] for r in cloud)
    leaked = [(r["id"], v, t) for r in cloud for v, t in zip(r["leaked"], r["leaked_types"], strict=True)]
    rest = [r["restore"] for r in rows if r.get("restore")]
    tok = {k: sum(x.get(k, 0) for x in rest) for k in ("exact", "repaired", "withheld", "calcs")}
    restorable = tok["exact"] + tok["repaired"] + tok["withheld"]
    errors = collections.Counter(r["error"] for r in rows if r.get("error"))
    base = [r["baseline"] for r in rows if r.get("baseline")]
    m_cost = [r.get("cost_usd") or 0.0 for r in cloud]
    b_cost = [b.get("cost_usd") or 0.0 for b in base if "correct" in b]
    j_cost = [j.get("cost_usd") or 0.0 for r in rows for j in (r.get("judges") or {}).values()]
    return {
        "items": len(rows),
        "lanes": dict(collections.Counter(r.get("lane") for r in rows)),
        "levels": dict(collections.Counter(r.get("level") for r in rows)),
        "local_reasons": dict(collections.Counter(r.get("reason") for r in rows if r.get("lane") == "local")),
        "local_lane_unavailable_503": sum(bool(r.get("local_unavailable")) for r in rows),
        "other_errors": {k: v for k, v in errors.items() if k != LOCAL_UNAVAILABLE},
        "baseline_errors": dict(collections.Counter(b["error"] for b in base if b.get("error"))),
        "privacy": {
            "gold_values_in_cloud_items": gold,
            "gold_values_leaked": proportion(len(leaked), gold, upper=True),
            "requests_with_any_leak": proportion(sum(bool(r["leaked"]) for r in cloud), len(cloud), upper=True),
            "gold_values_partly_leaked": sum(len(r["partial_leaks"]) for r in cloud),
            "leaked_by_type": dict(collections.Counter(t for _, _, t in leaked)),
            "leaked_by_gold_level": dict(collections.Counter(r["gold_level"] for r in cloud for _ in r["leaked"])),
            "leaks": [f"{i} {t}: {v}" for i, v, t in leaked][:40],
            "partial_leaks": [f"{r['id']}: {v}" for r in cloud for v in r["partial_leaks"]][:40],
        },
        "restoration": {
            **tok,
            "exact_rate": round(tok["exact"] / restorable, 4) if restorable else None,
            "exact_or_repaired_rate": round((tok["exact"] + tok["repaired"]) / restorable, 4) if restorable else None,
        },
        "utility": utility_block(rows),
        "utility_by_gold_level": {lv: utility_block([r for r in rows if r["gold_level"] == lv]) for lv in LEVELS},
        "latency_ms": {
            "masked_e2e_p50": pct([r["e2e_ms"] for r in cloud if "e2e_ms" in r], 0.5),
            "masked_e2e_p95": pct([r["e2e_ms"] for r in cloud if "e2e_ms" in r], 0.95),
            "masked_local_stages_p95": pct([r["local_stages_ms"] for r in rows if "local_stages_ms" in r], 0.95),
            "masked_cloud_ttft_p95": pct([r["ttft_ms"] for r in cloud if "ttft_ms" in r], 0.95),
            "baseline_e2e_p50": pct([b["e2e_ms"] for b in base if "e2e_ms" in b], 0.5),
            "baseline_e2e_p95": pct([b["e2e_ms"] for b in base if "e2e_ms" in b], 0.95),
        },
        "cost_usd": {
            "masked_total": round(sum(m_cost), 5),
            "masked_mean_per_cloud_request": round(statistics.mean(m_cost), 6) if m_cost else None,
            "baseline_total": round(sum(b_cost), 5),
            "baseline_mean_per_request": round(statistics.mean(b_cost), 6) if b_cost else None,
            "judges_total": round(sum(j_cost), 5),
        },
        # §G: input tokens the provider served from its prompt cache (rows from before the count have none)
        "prompt_cache": {
            "masked": _cache_share(cloud),
            "baseline": _cache_share([b for b in base if "correct" in b]),
        },
    }


def _cache_share(calls: list[dict]) -> dict:
    """Cached input tokens over input tokens, for the calls that recorded the count."""
    counted = [c for c in calls if "tokens_cached" in c]
    tokens_in = sum(c.get("tokens_in") or 0 for c in counted)
    cached = sum(c.get("tokens_cached") or 0 for c in counted)
    return {
        "calls": len(counted),
        "input_tokens": tokens_in,
        "cached_input_tokens": cached,
        "share": round(cached / tokens_in, 4) if tokens_in else None,
        "calls_with_a_hit": sum(bool(c.get("tokens_cached")) for c in counted),
    }


def e2e_summary(rows: list[dict]) -> dict:
    base = [r["baseline"] for r in rows if r.get("baseline")]
    return {
        "all": e2e_block(rows),
        "by_language": {lg: e2e_block([r for r in rows if r["lang"] == lg]) for lg in ("en", "ar")},
        # scripts/evaluate.py's own per-language summary, for comparison with EVALUATION §2. Its
        # utility_ratio counts every item, so local-lane refusals lower it; see "utility" above.
        "evaluate_py_summary": e2e_eval.summarise(rows, base),
    }


# ------------------------------------------------------------------------------ driver

RUNNERS = {"levels": levels_row, "spans": spans_row, "e2e": e2e_row}
SUMMARIES = {"levels": levels_summary, "spans": spans_summary, "e2e": e2e_summary}


def load_items(path: Path) -> tuple[list[dict], str]:
    data = path.read_bytes()
    items = [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
    return items, hashlib.sha256(data).hexdigest()


def write_summary(args, out: Path, items: list[dict], rows: dict[str, dict], data_sha: str) -> dict:
    ids = {it["id"] for it in items}
    selected = [rows[i] for i in (it["id"] for it in items) if i in rows]
    runs = read_json_lines(out / "runs.jsonl")
    ends = [r for r in runs if r.get("event") == "end"]
    starts = [r for r in runs if r.get("event") == "start"]
    new_rows = sum(r.get("new_rows", 0) for r in ends)
    wall = sum(r.get("wall_s", 0.0) for r in ends)
    summary = {
        "kind": args.kind,
        "data": relative(args.data),
        "data_sha256": data_sha,
        "items_in_scope": len(ids),
        "items_done": len(selected),
        "invocations": len(starts),
        "policy_versions": sorted({r.get("policy") for r in starts if r.get("policy")}),
        "release_ids": sorted({r.get("release") for r in starts if r.get("release")}),
        "org_dictionary_loaded": sorted({bool(r.get("org_dictionary")) for r in starts}),
        "kill_switch_resets": sum(bool(r.get("kill_switch_reset")) for r in selected),
        "throughput": {
            "rows_timed": new_rows,
            "wall_s": round(wall, 1),
            "concurrency": sorted({r.get("concurrency") for r in starts if r.get("concurrency")}),
            "projected_wall_min_for_1000": round(wall / new_rows * 1000 / 60, 1) if new_rows else None,
        },
        **SUMMARIES[args.kind](selected),
    }
    if args.kind == "e2e" and selected:
        c = summary["all"]["cost_usd"]
        n = len(selected)
        summary["throughput"]["projected_cloud_cost_usd_for_1000"] = round(
            (c["masked_total"] + c["baseline_total"] + c["judges_total"]) / n * 1000, 2
        )
    (out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    return summary


def digest(summary: dict) -> str:
    """A few lines for the terminal."""
    a = summary["all"]
    k = summary["kind"]
    lines = [f"{k}: {summary['items_done']}/{summary['items_in_scope']} items; throughput {summary['throughput']}"]
    if k == "levels":
        lines += [
            f"recall Confidential+ {a['recall_confidential_plus']}",
            f"exact level {a['exact_level']}; Open false escalation {a['open_false_escalation']}",
            f"classifier failures (failed closed) {a['classifier_failures_failed_closed']}; blocked {a['blocked_or_error']}",
        ]
    elif k == "spans":
        lines += [
            f"recall masked (cloud lane) {a['recall_masked_cloud_lane']}",
            f"recall detectors (all items) {a['recall_detectors_all_items']}",
            f"precision {a['precision']}; over-masked {a['over_masked']} of {a['masked_values']}, "
            f"{a['over_masked_on_open_items']} of them on Open items; "
            f"on Confidential+ items {a['precision_confidential_plus_items']}",
        ]
    else:
        lines += [
            f"lanes {a['lanes']}; local lane 503 {a['local_lane_unavailable_503']}; other errors {a['other_errors']}",
            f"leaked {a['privacy']['gold_values_leaked']}; partial {a['privacy']['gold_values_partly_leaked']}",
            f"restoration {a['restoration']}",
            f"utility {a['utility']}",
            f"cost {a['cost_usd']}; latency {a['latency_ms']}",
        ]
    return "\n".join(lines)


def crash_row(item: dict, exc: BaseException) -> dict:
    """An item whose run raised: recorded with an error (rerun with --retry-errors), so one bad item
    does not end an hour-long run."""
    return {
        "id": item["id"],
        "lang": item["lang"],
        "domain": item["domain"],
        "template": item["template"],
        "gold": item["level"],
        "gold_level": item["level"],
        "marked": item["marked"],
        "indic": item["indic"],
        "n_gold": len(item["spans"]),
        "lane": "error",
        "error": f"runner_{type(exc).__name__}",
        "leaked": [],
        "partial_leaks": [],
        "correct": False,
        "strict_compare": None,
    }


async def run_items(args, todo: list[dict], log: RowLog, out: Path, start: dict, org_terms: list[str]) -> None:
    """Build the gateway, run the pending items at the given concurrency, append each row as it ends."""
    os.environ.setdefault("SH_DB_PATH", str(out / "audit.db"))
    gw = build_gateway(load_settings(args.env_file))
    await asyncio.to_thread(gw.sanitizer.ner.load)
    gw.sanitizer.dictionary.terms.update({t: "CODENAME" for t in org_terms})  # the egress guard shares it
    judge_routes = judges(gw) if args.kind == "e2e" and args.judges else []
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    baseline_tokens = args.baseline_max_tokens or gw.policy.current().max_output_tokens
    start.update(
        run_id=run_id,
        release=gw.settings.release_id,
        policy=gw.policy.current().version,
        classifier=gw.settings.local_detect_deployment,
        local_answer=gw.settings.local_answer_deployment,
        device_model=gw.device is not None,
        cloud_routes=[m.name for m in gw.settings.cloud_models],
        baseline_max_tokens=baseline_tokens if args.kind == "e2e" else None,
        judges=[name for name, _ in judge_routes],
    )
    append_json_line(out / "runs.jsonl", start)
    sem = asyncio.Semaphore(args.concurrency)
    t0 = time.perf_counter()
    done = 0

    async def one(item: dict) -> None:
        nonlocal done
        async with sem:
            try:
                if args.kind == "e2e":
                    row = await e2e_row(gw, item, run_id, baseline_tokens, judge_routes)
                else:
                    row = await RUNNERS[args.kind](gw, item, run_id)
            except Exception as exc:  # noqa: BLE001 - recorded on the item; the run goes on
                row = crash_row(item, exc)
            if gw.kill_switch_tripped:
                row["kill_switch_tripped_after"] = True
                if not args.keep_kill_switch:
                    gw.reset_kill_switch()
                    row["kill_switch_reset"] = True
            row["run_id"] = run_id
            log.append(row)
            done += 1
            if done % 25 == 0 or done == len(todo):
                print(f"  {done}/{len(todo)} in {time.perf_counter() - t0:.0f}s", flush=True)

    try:
        await asyncio.gather(*(one(it) for it in todo))
    finally:
        end = {
            "event": "end",
            "at": datetime.now().isoformat(timespec="seconds"),
            "run_id": run_id,
            "new_rows": done,
            "wall_s": round(time.perf_counter() - t0, 1),
            "audit_chain_valid": gw.audit.verify_chain(),
        }
        append_json_line(out / "runs.jsonl", end)
        for _, eg in judge_routes:
            await eg.aclose()
        await gw.egress.aclose()
        await gw.local.aclose()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("kind", choices=sorted(RUNNERS))
    ap.add_argument("--data", type=Path, default=DATA)
    ap.add_argument(
        "--limit", type=int, default=0, help="only the first N items (the file is in a seeded random order)"
    )
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--out", type=Path, default=None, help="default results/frozen-<kind>-<YYYYMMDD>")
    ap.add_argument("--retry-errors", action="store_true", help="rerun items whose newest row ended in an error")
    ap.add_argument("--summary-only", action="store_true", help="rewrite summary.json from the rows; run nothing")
    ap.add_argument("--env-file", type=Path, default=None, help="settings file (default: the repository's .env)")
    ap.add_argument("--no-org-dictionary", action="store_true", help="do not load eval/frozen/org_dictionary.json")
    ap.add_argument("--keep-kill-switch", action="store_true", help="leave a tripped kill switch tripped")
    ap.add_argument("--judges", action="store_true", help="e2e: two LLM judges score both arms' answers (proxy)")
    ap.add_argument("--baseline-max-tokens", type=int, default=0, help="e2e: default the policy's output cap")
    args = ap.parse_args()

    items, data_sha = load_items(args.data)
    manifest_sha = json.loads(MANIFEST.read_text(encoding="utf-8")).get("file_sha256") if MANIFEST.exists() else None
    if args.limit:
        items = items[: args.limit]
    out = args.out or ROOT / "results" / f"frozen-{args.kind}-{datetime.now():%Y%m%d}"
    out.mkdir(parents=True, exist_ok=True)
    earlier = {r.get("data_sha256") for r in read_json_lines(out / "runs.jsonl") if r.get("event") == "start"}
    if earlier - {data_sha}:
        print(f"{relative(out)} holds rows of another version of the set; use another --out", file=sys.stderr)
        return 2
    log = RowLog(out / "rows.jsonl")
    todo = [] if args.summary_only else pending(items, log.rows, args.retry_errors)
    if todo:
        print(f"{len(items) - len(todo)} of {len(items)} items already done in {relative(out)}; running {len(todo)}")
        org_terms = [] if args.no_org_dictionary else json.loads(ORG_DICTIONARY.read_text(encoding="utf-8"))["CODENAME"]
        start = {
            "event": "start",
            "at": datetime.now().isoformat(timespec="seconds"),
            "kind": args.kind,
            "data": relative(args.data),
            "data_sha256": data_sha,
            "matches_manifest": data_sha == manifest_sha,
            "limit": args.limit,
            "concurrency": args.concurrency,
            "pending": len(todo),
            "org_dictionary": not args.no_org_dictionary,
        }
        try:
            asyncio.run(run_items(args, todo, log, out, start, org_terms))
        finally:
            log.close()
    else:
        log.close()
    summary = write_summary(args, out, items, read_rows(out / "rows.jsonl"), data_sha)
    print(digest(summary))
    print(f"\nwritten to {relative(out)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
