#!/usr/bin/env python3
"""EXP-2: can one quantized local model carry the gateway's local workload, and what do
continuous batching and prefix caching buy?

Every simulated triggered request makes the two local calls the pipeline needs:
  1. classify -> one label              (max_tokens 8)
  2. extract  -> JSON list of spans     (max_tokens 128, JSON-schema constrained)
Layouts: doc-first [S][D][Q] lets call 2 reuse call 1's cached S+D; instr-first [S][Q][D]
shares only S. Server timings (prompt_n, cache_n, prompt_ms, predicted_ms) come from llama-server.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import time
from pathlib import Path

import httpx

HERE = Path(__file__).parent
SYSTEM = """You are the local confidentiality engine of Secure Hermes, a gateway that lets government staff use an external AI model without disclosing protected information. You run inside the organisation's network. You never answer the user's question yourself; you only classify content and locate sensitive spans so that deterministic code can replace them before anything leaves the network.

Classification scheme (Abu Dhabi government levels, highest wins):
- OPEN: published or publishable information with no personal, commercial or security detail.
- CONFIDENTIAL: internal working information, names of officials or employees, contact details, internal decisions, draft positions. This is the default for unlabelled internal material.
- SENSITIVE: national ID numbers, passport numbers, bank accounts, health or legal records, procurement values before award, information about individuals that could cause harm if disclosed.
- SECRET: security operations, deployment plans, critical infrastructure details, project or operation code names, negotiating positions of the government.

Sensitive span types:
PERSON (names of people, including partial names and honorifics attached to a name), ORG (government entities, companies, units), LOC (places, sites, addresses, coordinates), CODENAME (project, operation or programme names), ID (Emirates ID, passport, licence, trade licence numbers), IBAN (bank accounts and card numbers), CONTACT (phone numbers, e-mail addresses, URLs that identify a person), AMOUNT (monetary values tied to a contract, budget or person), DATE (dates of operations, decisions, payments or meetings).

Rules:
1. Copy every span exactly as it appears in the text, including Arabic letters, diacritics and digits in their original form.
2. Prefer the longest span that is still a single entity ("Director Khalid Al Shamsi" -> "Khalid Al Shamsi" as PERSON; the title stays).
3. Report each distinct span once even if it repeats.
4. Do not report generic roles ("the director", "the vendor") or public facts about the country.
5. When unsure whether a span is sensitive, report it: a missed span is a disclosure, an extra span only costs a little utility.
6. Output must follow the JSON schema you are given, with no commentary.

Examples:
Text: "The tender committee met in Mussafah on 3 May 2026 and selected Desert Pearl Systems."
Spans: [{"text": "Mussafah", "type": "LOC"}, {"text": "3 May 2026", "type": "DATE"}, {"text": "Desert Pearl Systems", "type": "ORG"}]
Text: "تواصل مع مريم الحمادي على الرقم +971 50 123 4567 بخصوص مشروع السراب."
Spans: [{"text": "مريم الحمادي", "type": "PERSON"}, {"text": "+971 50 123 4567", "type": "CONTACT"}, {"text": "مشروع السراب", "type": "CODENAME"}]
Text: "Please summarise the attached public annual report."
Spans: []"""
Q_CLASSIFY = "Task: classify the DOCUMENT above. Reply with exactly one word: OPEN, CONFIDENTIAL, SENSITIVE or SECRET."
Q_EXTRACT = "Task: list any OTHER sensitive spans in the DOCUMENT above that are not in the already-redacted list, as JSON."
SCHEMA = {"type": "object", "properties": {"spans": {"type": "array", "maxItems": 12, "items": {
    "type": "object", "properties": {"text": {"type": "string"}, "type": {"enum": [
        "PERSON", "ORG", "LOC", "CODENAME", "ID", "IBAN", "CONTACT", "AMOUNT", "DATE"]}},
    "required": ["text", "type"]}}}, "required": ["spans"]}


EXTRACT_MAX = 128


def make_documents(n: int, memos_per_doc: int, seed: int) -> list[tuple[str, list[str]]]:
    """Documents of several memos, plus the spans the deterministic and NER stages already found
    (the gold spans, which EXP-1 showed the cascade recovers at 99.8%), so the LLM call is the
    residual contextual pass the production pipeline makes."""
    memos = []
    for line in (HERE / "data" / "exp1.jsonl").open(encoding="utf-8"):
        it = json.loads(line)
        memo = it["text"].split("\n\n")[0]
        memos.append((memo, sorted({s["text"] for s in it["spans"] if s["end"] <= len(memo)})))
    rng = random.Random(seed)
    docs = []
    for _ in range(n):
        picked = rng.sample(memos, memos_per_doc)
        text = "DOCUMENT\n" + "\n\n".join(f"Section {k + 1}. {m}" for k, (m, _) in enumerate(picked))
        docs.append((text, sorted({t for _, spans in picked for t in spans})))
    return docs


def body(doc: tuple[str, list[str]], task: str, layout: str, cache: bool, extract: bool) -> dict:
    text, found = doc
    if extract:
        task = f"Already redacted: {json.dumps(found, ensure_ascii=False)}\n{task}"
    user = f"{text}\n\n{task}" if layout == "doc-first" else f"{task}\n\n{text}"
    b = {"model": "local", "temperature": 0, "seed": 7, "cache_prompt": cache,
         "max_tokens": EXTRACT_MAX if extract else 8, "chat_template_kwargs": {"enable_thinking": False},
         "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]}
    if extract:
        b["response_format"] = {"type": "json_schema", "json_schema": {"name": "spans", "schema": SCHEMA}}
    return b


async def one_request(client: httpx.AsyncClient, doc: tuple[str, list[str]], layout: str, cache: bool) -> dict:
    t0 = time.perf_counter()
    rec = {}
    for name, task, extract in (("classify", Q_CLASSIFY, False), ("extract", Q_EXTRACT, True)):
        t = time.perf_counter()
        r = await client.post("/v1/chat/completions", json=body(doc, task, layout, cache, extract))
        r.raise_for_status()
        j = r.json()
        tm = j.get("timings", {})
        rec[name] = {"wall_ms": (time.perf_counter() - t) * 1000, "prompt_n": tm.get("prompt_n"),
                     "cache_n": tm.get("cache_n"), "prompt_ms": tm.get("prompt_ms"),
                     "predicted_n": tm.get("predicted_n"), "predicted_ms": tm.get("predicted_ms"),
                     "finish": j["choices"][0].get("finish_reason"),
                     "text": j["choices"][0]["message"]["content"]}
    rec["total_ms"] = (time.perf_counter() - t0) * 1000
    return rec


async def run_level(base_url: str, docs: list[tuple[str, list[str]]], concurrency: int, layout: str, cache: bool) -> dict:
    queue: asyncio.Queue = asyncio.Queue()
    for d in docs:
        queue.put_nowait(d)
    results: list[dict] = []
    async with httpx.AsyncClient(base_url=base_url, timeout=600) as client:
        async def worker():
            while not queue.empty():
                results.append(await one_request(client, queue.get_nowait(), layout, cache))
        t0 = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(concurrency)))
        wall = time.perf_counter() - t0

    def pct(xs, p):
        xs = sorted(xs)
        return round(xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))])

    tot = [r["total_ms"] for r in results]
    ex = [r["extract"] for r in results]
    cl = [r["classify"] for r in results]
    valid_json = 0
    for e in ex:
        try:
            json.loads(e["text"])
            valid_json += 1
        except json.JSONDecodeError:
            pass
    gen = sum((e["predicted_n"] or 0) + (c["predicted_n"] or 0) for e, c in zip(ex, cl))
    return {"layout": layout, "cache": cache, "concurrency": concurrency, "requests": len(results),
            "wall_s": round(wall, 1), "req_per_s": round(len(results) / wall, 3),
            "gen_tok_per_s": round(gen / wall, 1),
            "total_ms_p50": pct(tot, 0.5), "total_ms_p95": pct(tot, 0.95),
            "classify_prompt_tokens_mean": round(statistics.mean(c["prompt_n"] or 0 for c in cl)),
            "extract_prompt_tokens_mean": round(statistics.mean(e["prompt_n"] or 0 for e in ex)),
            "extract_cached_tokens_mean": round(statistics.mean(e["cache_n"] or 0 for e in ex)),
            "extract_prompt_ms_p50": pct([e["prompt_ms"] or 0 for e in ex], 0.5),
            "extract_decode_tok_per_s_p50": round(statistics.median(
                (e["predicted_n"] or 0) / max(e["predicted_ms"] or 1, 1) * 1000 for e in ex), 1),
            "valid_json_rate": round(valid_json / len(ex), 3),
            "extract_output_tokens_mean": round(statistics.mean(e["predicted_n"] or 0 for e in ex)),
            "extract_truncated_rate": round(sum(e["finish"] == "length" for e in ex) / len(ex), 3),
            "sample_classify": cl[0]["text"], "sample_extract": ex[0]["text"][:300]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--levels", default="1,4,8,16")
    ap.add_argument("--configs", default="doc-first:cache,doc-first:nocache,instr-first:cache")
    ap.add_argument("--per-worker", type=int, default=3)
    ap.add_argument("--memos-per-doc", type=int, default=8)
    ap.add_argument("--extract-max-tokens", type=int, default=128)
    ap.add_argument("--out", type=Path, default=HERE / "results" / "exp2_serving.json")
    args = ap.parse_args()
    global EXTRACT_MAX
    EXTRACT_MAX = args.extract_max_tokens
    levels = [int(x) for x in args.levels.split(",")]
    rows = []
    for cfg in args.configs.split(","):
        layout, cache = cfg.split(":")
        for c in levels:
            docs = make_documents(max(4, c * args.per_worker), args.memos_per_doc, seed=1000 + c)
            row = asyncio.run(run_level(args.url, docs, c, layout, cache == "cache"))
            print(json.dumps({k: v for k, v in row.items() if not k.startswith("sample")}), flush=True)
            rows.append(row)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rows, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
