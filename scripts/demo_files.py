#!/usr/bin/env python3
"""Write a small set of synthetic files for the demo video and for trying the portal by hand.

    python scripts/demo_files.py [--out var/demo]     (or: make demo-files)

Every name, ID, IBAN and amount is invented (``scripts/artifact_files.Facts``: coined vendors,
Luhn-valid Emirates IDs, mod-97-valid IBANs), so nothing real is ever uploaded. The files:

* award-memo.docx     Word memo with a Microsoft Purview "Confidential" label
* bids.xlsx           spreadsheet with a hidden sheet holding the approver's Emirates ID ("Highly Confidential")
* bids.csv            bare amounts under a money column (masked by ADR-24)
* scanned-award.pdf   an image-only page, read by the local vision model
* award-photo.jpg     a photographed memo
* memo-ar.docx        the Arabic memo
* tool.exe            an executable, refused with a message
* inbox/award.docx    for the agent to open itself: "read inbox/award.docx …" (copy into var/workspace)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import artifact_files as A  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "var" / "demo")
    ap.add_argument("--seed", type=int, default=20261110)
    args = ap.parse_args()
    en, ar = A.Facts.make(args.seed, "en"), A.Facts.make(args.seed + 1, "ar")
    files = {
        "award-memo.docx": A.docx(en, label="Confidential"),
        "bids.xlsx": A.xlsx(en),
        "bids.csv": A.csv(en),
        "scanned-award.pdf": A.scan_pdf(en),
        "award-photo.jpg": A.jpg(en),
        "memo-ar.docx": A.docx(ar, label=None),
        "tool.exe": A.EXE,
        "inbox/award.docx": A.docx(en, label=None),
    }
    for name, data in files.items():
        path = args.out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    print(f"wrote {len(files)} synthetic files to {args.out}")
    print(f"winner {en.winner} (AED {en.a1:,}), runner-up {en.loser} (AED {en.a2:,}), difference AED {en.diff:,}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
