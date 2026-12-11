#!/usr/bin/env python3
"""Helpers for scripts/build_submission.sh, which renders the documents as PDF (pandoc → .docx → PDF).

    report_style.py widths  IN.md OUT.md   size pipe-table columns by their content
    report_style.py diagrams IN.md OUT.md  replace mermaid blocks with the rendered PNGs
    report_style.py reference OUT.docx     pandoc's reference document with tighter page styles

Pandoc sizes the columns of a long pipe table from the dashes in its separator row, so a
``|---|---|`` table gets equal columns. ``widths`` rewrites only that row, in proportion to each
column's typical cell length, which GitHub's renderer ignores.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

SEP = re.compile(r"^\|(\s*:?-{3,}:?\s*\|)+\s*$")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def _width(cell: str) -> int:
    """Rough rendered width: inline code is set in a wider monospace font and does not wrap."""
    code = "".join(re.findall(r"`([^`]*)`", cell))
    return len(re.sub(r"[`*]", "", cell)) + len(code) // 2


def widths(src: Path, dst: Path) -> None:
    lines = src.read_text(encoding="utf-8").split("\n")
    out, i = [], 0
    while i < len(lines):
        if i + 1 < len(lines) and lines[i].startswith("|") and SEP.match(lines[i + 1]):
            j = i + 2
            while j < len(lines) and lines[j].startswith("|"):
                j += 1
            rows = [_cells(r) for r in [lines[i], *lines[i + 2 : j]]]
            n = len(rows[0])
            want, need = [], []
            for c in range(n):
                cells = [r[c] if c < len(r) else "" for r in rows]
                lens = sorted(_width(x) for x in cells)
                want.append(max(6, min(lens[int(0.75 * (len(lens) - 1))], 120)))  # 75th percentile: long cells wrap
                longest = max((len(w) for x in cells for w in re.sub(r"[`*]", "", x).split()), default=3)
                # A line holds about 100 characters: never break a word (bold text runs wider, hence + 4).
                need.append(min(longest + 4, 30) / 100)
            frac = [max(w / sum(want), nd) for w, nd in zip(want, need, strict=True)]
            dashes = [max(4, round(72 * f / sum(frac))) for f in frac]
            out += [lines[i], "|" + "|".join("-" * d for d in dashes) + "|", *lines[i + 2 : j]]
            i = j
        else:
            out.append(lines[i])
            i += 1
    dst.write_text("\n".join(out), encoding="utf-8")


def diagrams(src: Path, dst: Path) -> None:
    """Replace each ```mermaid block with its rendered PNG (docs/diagrams), once per diagram."""
    names = {"flowchart": "components", "stateDiagram": "state-machine", "sequenceDiagram": "sequence"}
    text = src.read_text(encoding="utf-8")

    def swap(m: re.Match) -> str:
        first = m.group(1).strip().split()[0] if m.group(1).strip() else ""
        name = next((v for k, v in names.items() if first.startswith(k)), None)
        image = f"diagrams/{name}.png"
        if name is None:
            return m.group(0)
        if image in text[: m.start()]:
            return ""  # the page already shows this diagram as an image
        return f"![{name.replace('-', ' ')}]({image})"

    dst.write_text(re.sub(r"```mermaid\n(.*?)```", swap, text, flags=re.S), encoding="utf-8")


def reference(dst: Path, landscape: bool = False, footer: str = "") -> None:
    """Pandoc's reference document with this project's margins and sizes.

    ``landscape`` turns the page for the wide tables (the matrix, the architecture tables);
    ``footer`` is one line at the foot of every page (project, author, course, commit)."""
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Cm, Pt

    subprocess.run(["pandoc", "-o", str(dst), "--print-default-data-file", "reference.docx"], check=True)
    doc = Document(str(dst))
    for section in doc.sections:
        section.left_margin = section.right_margin = Cm(1.5 if landscape else 2.0)
        section.top_margin = section.bottom_margin = Cm(1.5 if landscape else 2.0)
        if landscape:  # A4 turned; pandoc's default reference document states no page size
            section.orientation = WD_ORIENT.LANDSCAPE
            section.page_width, section.page_height = Cm(29.7), Cm(21.0)
        if footer:
            para = section.footer.paragraphs[0]
            para.text = footer
            for run in para.runs:
                run.font.size = Pt(8)
    sizes = {
        "Normal": 10.5,
        "Body Text": 10.5,
        "First Paragraph": 10.5,
        "Compact": 9.5,
        "Source Code": 8.5,
        "Heading 1": 16,
        "Heading 2": 13,
        "Heading 3": 11.5,
        "Title": 22,
        "Subtitle": 13,
        "Verbatim Char": 8.5,
    }
    for style in doc.styles:
        if style.name in sizes and style.font is not None:
            style.font.size = Pt(sizes[style.name])
    doc.save(str(dst))


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "widths":
        widths(Path(sys.argv[2]), Path(sys.argv[3]))
    elif cmd == "diagrams":
        diagrams(Path(sys.argv[2]), Path(sys.argv[3]))
    elif cmd == "reference":
        reference(
            Path(sys.argv[2]),
            landscape="--landscape" in sys.argv[3:],
            footer=" ".join(a for a in sys.argv[3:] if a != "--landscape"),
        )
    else:
        raise SystemExit(__doc__)
