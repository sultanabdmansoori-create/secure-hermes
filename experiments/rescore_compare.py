#!/usr/bin/env python3
"""Strict re-score of EXP-1 'compare' items: the vendor the answer names first must be the
cheaper one (answers take the form '<vendor> submitted the lower offer ...'), and the
recommended vendor must appear. The lenient scorer only checked that both names appeared."""
import json, re
from pathlib import Path
from veil_core import norm

HERE = Path(__file__).parent
items = {json.loads(l)["id"]: json.loads(l) for l in (HERE / "data" / "exp1.jsonl").open(encoding="utf-8")}
rows = [json.loads(l) for l in (HERE / "results" / "exp1_roundtrip.jsonl").open(encoding="utf-8")]
out = {}
for arm in ["RAW", "TOK", "UNI", "FAKE", "TOK+H", "E2E"]:
    for lang in ("en", "ar", "all"):
        sel = [r for r in rows if r["arm"] == arm and r["template"] == "compare" and (lang == "all" or r["lang"] == lang)]
        ok = 0
        for r in sel:
            it = items[r["id"]]
            vendors = [s["text"] for s in it["spans"] if s["slot"] in ("vendor", "vendor2")]
            cheaper, rec = it["answers"]
            f = norm(r["final"])
            pos = {v: f.find(norm(v)) for v in vendors if f.find(norm(v)) >= 0}
            first = min(pos, key=pos.get) if pos else None
            ok += int(first == cheaper and norm(rec) in f)
        out[f"{arm}|{lang}"] = {"n": len(sel), "strict_compare_accuracy": round(ok / len(sel), 4)}
print(json.dumps(out, indent=1))
(HERE / "results" / "exp1_compare_strict.json").write_text(json.dumps(out, indent=1))
