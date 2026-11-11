#!/usr/bin/env python3
"""Evaluate attachments end to end (FR2): the EXP-1 memos rendered into six file formats.

For each item and format: build the file → read it with the document service (real parsers,
real local vision model for images and scans) → put the extracted text and the question into a
turn → run the real gateway state machine (Core42 classifier, masking, guard, Azure Foundry,
restore). Measures, per format and language:

* extraction recall: gold values present in the text the document service extracted;
* leaks: gold values present in the payload that actually left (must be 0);
* answer accuracy: every expected value present in the restored answer;
* reading time per file.

    python scripts/evaluate_attachments.py [--per-lang 24] [--formats docx,pdf,...]
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import textwrap
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from evaluate import present  # noqa: E402

from secure_hermes.app import build_gateway  # noqa: E402
from secure_hermes.attachments.service import render  # noqa: E402
from secure_hermes.config import load_settings  # noqa: E402
from secure_hermes.gateway import Done, GatewayError, TextOut  # noqa: E402
from secure_hermes.textnorm import norm  # noqa: E402

FONT = "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"


def split(item: dict) -> tuple[str, str]:
    """Memo body and question (the dataset joins them with a blank line)."""
    memo, _, question = item["text"].rpartition("\n\n")
    return memo, question


def shaped(text: str) -> str:
    import arabic_reshaper
    from bidi.algorithm import get_display

    return get_display(arabic_reshaper.reshape(text)) if any("؀" <= c <= "ۿ" for c in text) else text


def to_png(memo: str, rtl: bool) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(FONT, 26)
    lines = [ln for para in memo.split("\n") for ln in textwrap.wrap(para, 70 if rtl else 80) or [""]]
    img = Image.new("RGB", (1400, 80 + 44 * len(lines)), "white")
    d = ImageDraw.Draw(img)
    for i, ln in enumerate(lines):
        s = shaped(ln)
        x = 1360 - d.textlength(s, font=font) if rtl else 40
        d.text((x, 40 + 44 * i), s, font=font, fill="black")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def to_docx(memo: str, rtl: bool) -> bytes:
    from docx import Document

    d = Document()
    d.add_heading("Memo", 1)
    for para in memo.split("\n"):
        d.add_paragraph(para)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def to_pptx(memo: str, rtl: bool) -> bytes:
    from pptx import Presentation

    p = Presentation()
    s = p.slides.add_slide(p.slide_layouts[1])
    s.shapes.title.text = "Memo"
    s.placeholders[1].text = memo
    buf = io.BytesIO()
    p.save(buf)
    return buf.getvalue()


def to_xlsx(memo: str, rtl: bool) -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Field", "Value"])
    for i, sentence in enumerate(s for s in memo.replace("\n", " ").split(". ") if s.strip()):
        ws.append([f"Line {i + 1}", sentence])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_pdf(memo: str, rtl: bool) -> bytes:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(TTFont("AU", FONT))
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.setFont("AU", 11)
    y = 780
    for para in memo.split("\n"):
        for ln in textwrap.wrap(para, 85) or [""]:
            if rtl:
                c.drawRightString(540, y, shaped(ln))
            else:
                c.drawString(56, y, ln)
            y -= 16
    c.save()
    return buf.getvalue()


def to_scan(memo: str, rtl: bool) -> bytes:
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    png = to_png(memo, rtl)
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawImage(ImageReader(io.BytesIO(png)), 30, 400, width=540, preserveAspectRatio=True, anchor="sw")
    c.save()
    return buf.getvalue()


BUILDERS = {"docx": to_docx, "pptx": to_pptx, "xlsx": to_xlsx, "pdf": to_pdf, "scan.pdf": to_scan, "png": to_png}


async def run_one(gw, item: dict, fmt: str, run_id: str) -> dict:
    memo, question = split(item)
    rtl = item["lang"] == "ar"
    data = BUILDERS[fmt](memo, rtl)
    t0 = time.perf_counter()
    att = await gw.documents.ingest(f"{item['id']}.{fmt}", data)
    read_ms = (time.perf_counter() - t0) * 1000
    extracted = norm(att.text)
    gold = [s["text"] for s in item["spans"]]
    found = [g for g in gold if present(g, extracted)]
    row = {
        "id": item["id"],
        "lang": item["lang"],
        "format": fmt,
        "read_ms": read_ms,
        "n_gold": len(gold),
        "extracted": len(found),
        "images_read": att.images_read,
        "label": att.effective_level.name if att.effective_level else None,
    }
    body = {"messages": [{"role": "user", "content": f"{render(att)}\n\n{question}"}]}
    try:
        turn = await gw.prepare(body, f"att-{run_id}-{item['id']}-{fmt}", None)
    except GatewayError as exc:
        return {**row, "lane": "blocked", "error": exc.code}
    sent = norm(json.dumps(turn.outbound or [], ensure_ascii=False))
    row["leaked"] = [g for g in gold if turn.lane == "cloud" and present(g, sent)]
    parts, done = [], None
    try:
        async for ev in gw.execute(turn):
            if isinstance(ev, TextOut):
                parts.append(ev.text)
            elif isinstance(ev, Done):
                done = ev
    except GatewayError as exc:
        row["error"] = exc.code
    answer = "".join(parts)
    # Only expected answers that the file actually contained can be expected back.
    expected = [a for a in item["answers"] if present(a, extracted)]
    return {
        **row,
        "lane": turn.lane,
        "level": turn.level.name,
        "reason": turn.reason,
        "correct": bool(expected) and all(present(a, norm(answer)) for a in expected),
        "answerable": len(expected) == len(item["answers"]),
        "e2e_ms": (time.perf_counter() - t0) * 1000,
        "answer_lane": done.lane if done else None,
    }


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-lang", type=int, default=24)
    ap.add_argument("--formats", default=",".join(BUILDERS))
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    items = [json.loads(line) for line in (ROOT / "experiments" / "data" / "exp1.jsonl").open(encoding="utf-8")]
    picked = [it for lang in ("en", "ar") for it in [i for i in items if i["lang"] == lang][: args.per_lang]]
    formats = args.formats.split(",")
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = args.out or ROOT / "results" / f"attachments-{run_id}"
    out.mkdir(parents=True, exist_ok=True)
    import os

    os.environ.setdefault("SH_DB_PATH", str(out / "audit.db"))
    gw = build_gateway(load_settings())
    await asyncio.to_thread(gw.sanitizer.ner.load)
    sem = asyncio.Semaphore(args.concurrency)

    async def guarded(it, fmt):
        async with sem:
            try:
                return await run_one(gw, it, fmt, run_id)
            except Exception as exc:  # noqa: BLE001 - recorded per row
                return {"id": it["id"], "lang": it["lang"], "format": fmt, "error": f"{type(exc).__name__}: {exc}"}

    t0 = time.perf_counter()
    rows = await asyncio.gather(*(guarded(it, f) for it in picked for f in formats))
    summary = {
        "run_id": run_id,
        "items_per_lang": args.per_lang,
        "formats": formats,
        "wall_s": round(time.perf_counter() - t0, 1),
        "audit_chain_valid": gw.audit.verify_chain(),
        "by_format": {},
    }
    for fmt in formats:
        for lang in ("en", "ar", "all"):
            sel = [r for r in rows if r["format"] == fmt and (lang == "all" or r["lang"] == lang) and "read_ms" in r]
            if not sel:
                continue
            cloud = [r for r in sel if r.get("lane") == "cloud"]
            gold = sum(r["n_gold"] for r in sel)
            reads = sorted(r["read_ms"] for r in sel)
            summary["by_format"].setdefault(fmt, {})[lang] = {
                "files": len(sel),
                "errors": sum(1 for r in sel if r.get("error")),
                "extraction_recall": round(sum(r["extracted"] for r in sel) / gold, 4) if gold else None,
                "cloud_lane": len(cloud),
                "local_lane": sum(r.get("lane") == "local" for r in sel),
                "gold_in_cloud_payloads": sum(r["n_gold"] for r in cloud),
                "gold_leaked": sum(len(r.get("leaked", [])) for r in cloud),
                "answer_correct": round(sum(bool(r.get("correct")) for r in sel) / len(sel), 4),
                "read_ms_p50": round(reads[len(reads) // 2], 0),
                "read_ms_p95": round(reads[int(0.95 * (len(reads) - 1))], 0),
            }
    (out / "rows.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    await gw.egress.aclose()
    await gw.local.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
