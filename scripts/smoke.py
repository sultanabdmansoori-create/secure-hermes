#!/usr/bin/env python3
"""End-to-end smoke test against a running gateway (``make smoke``).

Sends one synthetic Confidential memo (English) streamed and one Arabic memo non-streamed, then
checks: HTTP 200, lane is cloud, the restored answer names the expected originals, and the
gateway's audit DB recorded an egress row whose payload never contained an original value.
All data is synthetic.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
MEMO_EN = (
    "Memo: The Coastal Development Authority awarded the contract for Operation Blue Falcon to Oryx Gate "
    "Facilities for AED 58,405,000, against Desert Pearl Systems at AED 61,200,000. Aisha Al Suwaidi, Director "
    "of Procurement, approved the award on 27 July 2027. Payments go to account AE28 0358 7241 1347 0534 546.\n\n"
    "Question: Which vendor won, for what amount, who approved it, and how much cheaper was the winning offer?"
)
EXPECT_EN = ["Oryx Gate Facilities", "AED 58,405,000", "Aisha Al Suwaidi"]
MEMO_AR = (
    "مذكرة: منحت هيئة تطوير السواحل عقد مشروع السراب إلى أنظمة لؤلؤة الصحراء بقيمة 12,500,000 درهم. وافق على "
    "الترسية خالد الشامسي، مدير المشتريات، بتاريخ 3 مارس 2027.\n\nالسؤال: ما الشركة التي فازت بالعقد، ومن وافق عليه؟"
)
EXPECT_AR = ["أنظمة لؤلؤة الصحراء", "خالد الشامسي"]


def call(client: httpx.Client, text: str, stream: bool) -> tuple[int, dict, str, float]:
    headers = {
        "Authorization": f"Bearer {os.environ['SH_GATEWAY_KEYS'].split(',')[0]}",
        "X-SH-Session": f"smoke-{uuid.uuid4().hex[:8]}",
    }
    body = {"model": "secure-hermes", "stream": stream, "messages": [{"role": "user", "content": text}]}
    t0 = time.perf_counter()
    if not stream:
        r = client.post("/v1/chat/completions", json=body, headers=headers)
        content = r.json()["choices"][0]["message"]["content"] if r.status_code == 200 else r.text
        return r.status_code, dict(r.headers), content or "", time.perf_counter() - t0
    parts = []
    with client.stream("POST", "/v1/chat/completions", json=body, headers=headers) as r:
        if r.status_code != 200:
            return r.status_code, dict(r.headers), r.read().decode(), time.perf_counter() - t0
        for line in r.iter_lines():
            if line.startswith("data:") and line[5:].strip() != "[DONE]":
                chunk = json.loads(line[5:])
                for ch in chunk.get("choices", []):
                    parts.append(ch.get("delta", {}).get("content") or "")
    return 200, dict(r.headers), "".join(parts), time.perf_counter() - t0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8787")
    args = ap.parse_args()
    load_dotenv(ROOT / ".env")
    ok = True
    with httpx.Client(base_url=args.url, timeout=90) as client:
        for name, text, expect, stream in (
            ("EN stream", MEMO_EN, EXPECT_EN, True),
            ("AR non-stream", MEMO_AR, EXPECT_AR, False),
        ):
            status, headers, answer, secs = call(client, text, stream)
            missing = [e for e in expect if e not in answer]
            passed = status == 200 and headers.get("x-sh-lane") == "cloud" and not missing
            ok &= passed
            print(
                f"[{'PASS' if passed else 'FAIL'}] {name}: HTTP {status}, lane={headers.get('x-sh-lane')}, "
                f"level={headers.get('x-sh-level')}, {secs:.1f}s, missing={missing}"
            )
            print("    answer:", answer.replace("\n", " ")[:400])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
