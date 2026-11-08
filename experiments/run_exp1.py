#!/usr/bin/env python3
"""EXP-1: does mask -> cloud reasoning -> restore keep answers correct, and does anything leak?

Part A  detection ablation on 96 bilingual items: rules, +dictionary, +GLiNER, +local LLM.
Part B  round trip on six arms through an OpenAI-compatible chat endpoint that stands in for
        the cloud model: RAW (unmasked baseline), TOK [PERSON_1], UNI ⟦PERSON_1⟧, FAKE (realistic
        surrogates), TOK+H (tokens + locally computed order hints) on gold spans, and E2E
        (TOK+H on the spans the full cascade actually detected).
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import statistics
import time
import zlib
from pathlib import Path

import httpx
from faker import Faker

from veil_core import (LlmDetector, NerDetector, Span, Vault, detect_dictionary, detect_rules, fold,
                       mask, merge, norm, relation_hints, restore_tokens, restore_values, timed,
                       token_maker, amount_value)

HERE = Path(__file__).parent
SYSTEM = ("You are an assistant for government analysts. Answer the question using only the memo. "
          "Reply in the language of the question, in one or two sentences. Quote names, amounts and "
          "dates exactly as written in the memo.")
TOKEN_CLAUSE = (" Some values appear as placeholders such as {ex}. Treat each placeholder as the real "
                "value, copy it exactly as written, and never translate, alter or invent placeholders.")
HINT_LABEL = {"en": "Placeholder facts (computed locally): ", "ar": "حقائق عن العناصر المستبدلة (محسوبة محلياً): "}


# ------------------------------------------------------------------ Part A: detection

def coverage(g: Span, preds: list[Span]) -> float:
    hit = bytearray(g.end - g.start)
    for p in preds:
        for i in range(max(g.start, p.start), min(g.end, p.end)):
            hit[i - g.start] = 1
    return sum(hit) / len(hit)


def detection_ablation(items, dictionary, ner, llm) -> tuple[dict, dict]:
    configs = ["R", "R+D", "R+D+N", "R+D+N+L"]
    rows, spans_by_cfg = [], {c: {} for c in configs}
    for it in items:
        text, gold = it["text"], [Span(s["start"], s["end"], s["type"], "gold") for s in it["spans"]]
        r, t_r = timed(detect_rules, text)
        d, t_d = timed(detect_dictionary, text, dictionary)
        n, t_n = timed(ner, text)
        base = merge(r + d + n)
        l, t_l = timed(llm, text, base) if llm else ([], 0.0)
        stages = {"R": (r, t_r), "R+D": (r + d, t_r + t_d), "R+D+N": (r + d + n, t_r + t_d + t_n),
                  "R+D+N+L": (r + d + n + l, t_r + t_d + t_n + t_l)}
        for cfg, (raw, ms) in stages.items():
            pred = merge(raw)
            spans_by_cfg[cfg][it["id"]] = pred
            cov = [coverage(g, pred) for g in gold]
            fp = sum(1 for p in pred if all(p.end <= g.start or p.start >= g.end for g in gold))
            rows.append({"id": it["id"], "lang": it["lang"], "cfg": cfg, "gold": len(gold),
                         "full": sum(c == 1 for c in cov), "partial": sum(0 < c < 1 for c in cov),
                         "missed": sum(c == 0 for c in cov), "pred": len(pred), "fp": fp, "ms": ms,
                         "missed_types": ";".join(sorted({g.type for g, c in zip(gold, cov) if c < 1}))})
    summary = {}
    for cfg in configs:
        for lang in ("en", "ar", "all"):
            sel = [x for x in rows if x["cfg"] == cfg and (lang == "all" or x["lang"] == lang)]
            gold, full = sum(x["gold"] for x in sel), sum(x["full"] for x in sel)
            pred, fp = sum(x["pred"] for x in sel), sum(x["fp"] for x in sel)
            summary[f"{cfg}|{lang}"] = {
                "span_recall_full": round(full / gold, 4), "partial": sum(x["partial"] for x in sel),
                "missed": sum(x["missed"] for x in sel),
                "requests_leaking": round(sum(x["full"] < x["gold"] for x in sel) / len(sel), 4),
                "precision": round((pred - fp) / pred, 4) if pred else None,
                "ms_mean": round(statistics.mean(x["ms"] for x in sel), 1),
                "ms_p95": round(sorted(x["ms"] for x in sel)[int(0.95 * (len(sel) - 1))], 1)}
    with (OUT / "exp1_detection.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return summary, spans_by_cfg


# ------------------------------------------------------------------ Part B: round trip

def fake_maker(lang: str, item_text: str, spans: list[Span], seed: int):
    """Realistic surrogates. Amounts keep their order so comparisons stay answerable."""
    rng, fk = random.Random(seed), Faker("en_US" if lang == "en" else "ar_AA")
    fk.seed_instance(seed)
    pools = {
        "ORG": (["Northwind Holdings", "Contoso Works", "Fabrikam Partners", "Tailspin Services",
                 "Litware Group", "Adatum Solutions", "Proseware Trading", "Wingtip Industries"] if lang == "en" else
                ["شركة النخبة المتحدة", "مؤسسة الريادة الحديثة", "مجموعة الأفق الجديد", "شركة البيان المتكاملة",
                 "مؤسسة الإتقان", "مجموعة المدار", "شركة الرواد", "مؤسسة الضياء"]),
        "LOC": (["Northport", "Westfield", "Cedar Bay", "Stonebridge", "Lakeside", "Redhill"] if lang == "en" else
                ["الواحة الشمالية", "المرفأ الغربي", "الكثيب", "الرابية", "السهل", "النخيل"]),
        "CODENAME": (["Project Nightjar", "Operation Copper", "Project Lantern", "Initiative Kestrel"] if lang == "en" else
                     ["مشروع القمر", "عملية النحاس", "مشروع الفانوس", "مبادرة الباز"]),
    }
    for p in pools.values():
        rng.shuffle(p)
    originals = sorted({item_text[s.start:s.end] for s in spans if s.type == "AMOUNT"},
                       key=lambda a: amount_value(a) or 0)
    fakes = sorted(rng.sample(range(300, 99_000), len(originals)))
    amount_map = {norm(o): (f"AED {v * 1000:,}" if lang == "en" else f"{v * 1000:,} درهم")
                  for o, v in zip(originals, fakes)}
    months = ["March", "June", "October"] if lang == "en" else ["مارس", "يونيو", "أكتوبر"]

    def make(t: str, n: int, orig: str) -> str:
        if t == "PERSON":
            return f"{fk.first_name()} {fk.last_name()}"
        if t in pools:
            return pools[t][(n - 1) % len(pools[t])]
        if t == "AMOUNT":
            return amount_map.get(norm(orig), "AED 1,000")
        if t == "DATE":
            return f"{rng.randint(1, 28)} {rng.choice(months)} {rng.choice([2026, 2027])}"
        if t == "CONTACT":
            return f"contact{n}@example.org" if "@" in orig else f"+971 5{rng.randint(0, 9)} {rng.randint(100, 999)} {rng.randint(1000, 9999)}"
        if t == "ID":
            return f"784-{rng.randint(1960, 2004)}-{rng.randint(0, 9_999_999):07d}-{rng.randint(0, 9)}"
        if t == "IBAN":
            return "AE" + " ".join(f"{rng.randint(0, 9999):04d}" for _ in range(5)) + f" {rng.randint(0, 999):03d}"
        return f"[{t}_{n}]"
    return make


def build(item, arm: str, spans: list[Span] | None) -> tuple[str, str, Vault | None, str]:
    lang, text = item["lang"], item["text"]
    if arm == "RAW":
        return SYSTEM, text, None, "none"
    style = "uni" if arm == "UNI" else ("fake" if arm == "FAKE" else "tok")
    vault = Vault(session_id=f"{item['id']}:{arm}")
    # crc32, not hash(): str hashes are salted per process, which made the recorded FAKE run unrepeatable
    make = fake_maker(lang, text, spans, seed=zlib.crc32(item["id"].encode()) & 0xFFFF) if style == "fake" else token_maker(style)
    masked = mask(text, spans, vault, make)
    system = SYSTEM if style == "fake" else SYSTEM + TOKEN_CLAUSE.format(ex="⟦PERSON_1⟧" if style == "uni" else "[PERSON_1]")
    if arm in ("TOK+H", "E2E"):
        hints = relation_hints(vault)
        if hints:
            masked += "\n\n" + HINT_LABEL[lang] + "; ".join(hints)
    return system, masked, vault, style


async def chat(client: httpx.AsyncClient, system: str, user: str, args) -> tuple[str, float]:
    body = {"model": "local", "temperature": 0, "max_tokens": 200, "seed": 7,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if args.no_think:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    t0 = time.perf_counter()
    r = await client.post("/v1/chat/completions", json=body)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"], (time.perf_counter() - t0) * 1000


async def round_trip(items, e2e_spans, args) -> list[dict]:
    arms = ["RAW", "TOK", "UNI", "FAKE", "TOK+H", "E2E"]
    sem = asyncio.Semaphore(args.concurrency)
    results = []
    async with httpx.AsyncClient(base_url=args.llm, timeout=300) as client:
        async def one(item, arm):
            gold = [Span(s["start"], s["end"], s["type"], "gold") for s in item["spans"]]
            spans = e2e_spans[item["id"]] if arm == "E2E" else gold
            system, user, vault, style = build(item, arm, spans)
            async with sem:
                out, ms = await chat(client, system, user, args)
            if style in ("tok", "uni"):
                final, st = restore_tokens(out, vault, style)
            elif style == "fake":
                final, st = restore_values(out, vault)
            else:
                final, st = out, {}
            hits = [norm(a) in norm(final) for a in item["answers"]]
            outbound_leaks = sum(norm(s["text"]) in norm(user) for s in item["spans"]) if vault else None
            results.append({"id": item["id"], "lang": item["lang"], "template": item["template"], "arm": arm,
                            "correct": all(hits), "credit": sum(hits) / len(hits), "ms": round(ms),
                            "outbound_leaks": outbound_leaks, **st, "outbound": user, "output": out, "final": final})
        await asyncio.gather(*(one(it, arm) for it in items for arm in arms))
    return results


def summarize_rt(res: list[dict]) -> dict:
    out = {}
    for arm in ["RAW", "TOK", "UNI", "FAKE", "TOK+H", "E2E"]:
        for lang in ("en", "ar", "all"):
            sel = [r for r in res if r["arm"] == arm and (lang == "all" or r["lang"] == lang)]
            base = [r for r in res if r["arm"] == "RAW" and (lang == "all" or r["lang"] == lang)]
            acc = statistics.mean(r["correct"] for r in sel)
            row = {"accuracy": round(acc, 4), "credit": round(statistics.mean(r["credit"] for r in sel), 4),
                   "utility_vs_raw": round(acc / statistics.mean(r["correct"] for r in base), 4),
                   "compare_accuracy": round(statistics.mean(r["correct"] for r in sel if r["template"] == "compare"), 4),
                   "ms_p50": statistics.median(r["ms"] for r in sel)}
            if arm in ("TOK", "UNI", "TOK+H", "E2E"):
                ex, rp, un = (sum(r.get(k, 0) for r in sel) for k in ("exact", "repaired", "unknown"))
                row |= {"token_exact_rate": round(ex / max(ex + rp + un, 1), 4), "repaired": rp, "unknown": un,
                        "outputs_with_unknown": sum(r.get("unknown", 0) > 0 for r in sel)}
            if arm == "FAKE":
                row["outputs_with_unrestored_fragments"] = sum(r.get("unrestored_fragments", 0) > 0 for r in sel)
            if arm != "RAW":
                row["outbound_gold_strings_leaked"] = sum(r["outbound_leaks"] or 0 for r in sel)
            out[f"{arm}|{lang}"] = row
    return out


def main() -> None:
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=HERE / "data" / "exp1.jsonl")
    ap.add_argument("--llm", default="http://127.0.0.1:8080")
    ap.add_argument("--ner-model", default="urchade/gliner_multi_pii-v1")
    ap.add_argument("--ner-threshold", type=float, default=0.4)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--no-think", action="store_true")
    ap.add_argument("--out", type=Path, default=HERE / "results")
    args = ap.parse_args()
    OUT = args.out
    OUT.mkdir(parents=True, exist_ok=True)
    items = [json.loads(line) for line in args.data.open(encoding="utf-8")]
    dictionary = json.loads((args.data.parent / "org_dictionary.json").read_text(encoding="utf-8"))

    t0 = time.perf_counter()
    ner = NerDetector(args.ner_model, args.ner_threshold, args.device)
    ner(items[0]["text"])                                   # warm-up, excluded from timings
    llm = LlmDetector(args.llm)
    det_summary, spans_by_cfg = detection_ablation(items, dictionary, ner, llm)
    print(json.dumps(det_summary, indent=1))
    rt = asyncio.run(round_trip(items, spans_by_cfg["R+D+N+L"], args))
    rt_summary = summarize_rt(rt)
    print(json.dumps(rt_summary, indent=1, ensure_ascii=False))
    with (OUT / "exp1_roundtrip.jsonl").open("w", encoding="utf-8") as f:
        for r in sorted(rt, key=lambda r: (r["id"], r["arm"])):
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (OUT / "exp1_summary.json").write_text(json.dumps(
        {"detection": det_summary, "round_trip": rt_summary, "items": len(items),
         "gold_spans": sum(len(i["spans"]) for i in items), "ner_model": args.ner_model,
         "ner_threshold": args.ner_threshold, "wall_s": round(time.perf_counter() - t0)}, indent=1, ensure_ascii=False))


OUT = HERE / "results"
if __name__ == "__main__":
    main()
