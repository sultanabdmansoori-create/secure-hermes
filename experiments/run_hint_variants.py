#!/usr/bin/env python3
"""EXP-1b: which form of relation hint lets the cloud model compare masked amounts?

Runs only the 24 'compare' items with gold spans masked as [TYPE_n] tokens, varying the hint:
  symbolic  '[AMOUNT_1] < [AMOUNT_2]' after the question (the EXP-1 TOK+H arm)
  worded    '[AMOUNT_1] is lower than [AMOUNT_2]' before the question
  inline    the token itself carries its rank: '[AMOUNT_1] (lower amount)'
Strict score: the vendor named first is the cheaper one and the recommended vendor appears.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import httpx

from veil_core import Span, Vault, amount_value, mask, norm, restore_tokens, token_maker

HERE = Path(__file__).parent
SYSTEM = ("You are an assistant for government analysts. Answer the question using only the memo. "
          "Reply in the language of the question, in one or two sentences. Quote names, amounts and "
          "dates exactly as written in the memo. Some values appear as placeholders such as [PERSON_1]. "
          "Treat each placeholder as the real value, copy it exactly as written, and never translate, "
          "alter or invent placeholders.")
WORDS = {"en": ("Note (computed locally from the real values): {lo} is lower than {hi}.", " (lower amount)", " (higher amount)"),
         "ar": ("ملاحظة (محسوبة محلياً من القيم الحقيقية): {lo} أقل من {hi}.", " (المبلغ الأقل)", " (المبلغ الأعلى)")}
Q_MARK = {"en": "\n\nQuestion: ", "ar": "\n\nالسؤال: "}


def build(item: dict, variant: str) -> tuple[str, Vault]:
    lang = item["lang"]
    vault = Vault(f"{item['id']}:{variant}")
    spans = [Span(s["start"], s["end"], s["type"], "gold") for s in item["spans"]]
    masked = mask(item["text"], spans, vault, token_maker("tok"))
    amts = sorted((amount_value(vault.reveal(t)), t) for t in vault.surrogates() if vault.type_of(t) == "AMOUNT")
    (_, lo), (_, hi) = amts[0], amts[-1]
    sentence, lo_tag, hi_tag = WORDS[lang]
    if variant == "symbolic":
        label = "Placeholder facts (computed locally): " if lang == "en" else "حقائق عن العناصر المستبدلة (محسوبة محلياً): "
        masked += f"\n\n{label}{lo} < {hi}"
    elif variant == "worded":
        memo, question = masked.split(Q_MARK[lang], 1)
        masked = f"{memo}\n\n{sentence.format(lo=lo, hi=hi)}{Q_MARK[lang]}{question}"
    elif variant == "inline":
        memo, question = masked.split(Q_MARK[lang], 1)
        memo = memo.replace(lo, lo + lo_tag, 1).replace(hi, hi + hi_tag, 1)
        masked = f"{memo}{Q_MARK[lang]}{question}"
    return masked, vault


def strict_ok(item: dict, final: str) -> bool:
    vendors = [s["text"] for s in item["spans"] if s["slot"] in ("vendor", "vendor2")]
    cheaper, rec = item["answers"]
    f = norm(final)
    pos = {v: f.find(norm(v)) for v in vendors if f.find(norm(v)) >= 0}
    return bool(pos) and min(pos, key=pos.get) == cheaper and norm(rec) in f


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", default="http://127.0.0.1:8080")
    ap.add_argument("--concurrency", type=int, default=4)
    args = ap.parse_args()
    items = [json.loads(l) for l in (HERE / "data" / "exp1.jsonl").open(encoding="utf-8")]
    items = [it for it in items if it["template"] == "compare"]
    sem = asyncio.Semaphore(args.concurrency)
    rows = []
    async with httpx.AsyncClient(base_url=args.llm, timeout=300) as client:
        async def one(item, variant):
            user, vault = build(item, variant)
            body = {"model": "local", "temperature": 0, "max_tokens": 200, "seed": 7,
                    "chat_template_kwargs": {"enable_thinking": False},
                    "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]}
            async with sem:
                r = await client.post("/v1/chat/completions", json=body)
            out = r.json()["choices"][0]["message"]["content"]
            final, st = restore_tokens(out, vault, "tok")
            rows.append({"id": item["id"], "lang": item["lang"], "variant": variant, "ok": strict_ok(item, final),
                         **st, "outbound": user, "output": out})
        await asyncio.gather(*(one(it, v) for it in items for v in ("symbolic", "worded", "inline")))
    summary = {}
    for v in ("symbolic", "worded", "inline"):
        for lang in ("en", "ar", "all"):
            sel = [r for r in rows if r["variant"] == v and (lang == "all" or r["lang"] == lang)]
            summary[f"{v}|{lang}"] = {"n": len(sel), "strict_compare_accuracy": round(sum(r["ok"] for r in sel) / len(sel), 4),
                                      "unknown_tokens": sum(r["unknown"] for r in sel)}
    print(json.dumps(summary, indent=1))
    (HERE / "results" / "exp1b_hints.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
