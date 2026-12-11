"""Render a ``Doc`` as Word, PDF, Excel, PowerPoint, HTML, CSV, Markdown, JSON or plain text.

Everything runs on this machine with libraries already in the environment (python-docx,
openpyxl, python-pptx, reportlab) and, when it is installed, LibreOffice headless: a PDF is the
Word document converted by LibreOffice (right-to-left Arabic and fonts come out right), and a
workbook with formulas is recalculated by it so that the values are stored next to the formulas.
Nothing is fetched: no remote image, font or link is embedded, formulas are limited to cell
functions (spec.SAFE_FUNCTIONS), HTML has no script, and CSV cells that a spreadsheet would run
as formulas are quoted.
"""

from __future__ import annotations

import colorsys
import contextlib
import csv
import html
import io
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import REPO_ROOT
from .spec import (
    Block,
    Doc,
    Sheet,
    Slide,
    SpecError,
    Table,
    blocks_of,
    cell,
    has_arabic,
    is_rtl,
    money,
    sheets_of,
    slides_of,
    top_heading,
)

FORMATS = ("docx", "pdf", "xlsx", "pptx", "html", "md", "csv", "json", "txt")
ALIASES = {
    "word": "docx",
    "excel": "xlsx",
    "powerpoint": "pptx",
    "ppt": "pptx",
    "markdown": "md",
    "htm": "html",
    "text": "txt",
}
THEMES_DIR = REPO_ROOT / "var" / "skills" / "theme-factory" / "themes"


@dataclass
class Rendered:
    """A rendered file: its bytes, a short summary for the model, and warnings."""

    data: bytes
    summary: str  # e.g. "3 pages", "8 slides", "2 sheets, 41 rows"
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- theme


@dataclass(frozen=True)
class Theme:
    """Four colours (hex, no #): dark, accent, soft and light."""

    dark: str = "12343B"
    accent: str = "0F766E"
    soft: str = "CCFBF1"
    light: str = "F8FAFC"
    name: str = "secure-hermes"


def _lum(hexcode: str) -> float:
    r, g, b = (int(hexcode[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def load_theme(name: str, themes_dir: Path = THEMES_DIR) -> tuple[Theme, str | None]:
    """A theme by name: one of theme-factory's palettes (the Anthropic skill, when installed), else
    the default. Returns the theme and a warning when the name was not found."""
    if not name or name in ("default", "secure-hermes"):
        return Theme(), None
    slug = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    path = themes_dir / f"{slug}.md"
    if not path.is_file():
        known = sorted(p.stem for p in themes_dir.glob("*.md")) if themes_dir.is_dir() else []
        return Theme(), f"theme {name!r} not found (known: {', '.join(known) or 'none installed'}); used the default"
    colours = [c.upper() for c in re.findall(r"#([0-9A-Fa-f]{6})\b", path.read_text(encoding="utf-8"))[:6]]
    if len(colours) < 3:
        return Theme(), f"theme {name!r} has no palette; used the default"
    by_lum = sorted(dict.fromkeys(colours), key=_lum)
    dark, light = by_lum[0], by_lum[-1]
    middle = by_lum[1:-1] or [dark]

    def sat(h: str) -> float:
        return colorsys.rgb_to_hls(*(int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)))[2]

    accent = max(middle, key=sat)
    soft = next((c for c in middle if c != accent), light)
    return Theme(dark, accent, soft, light, slug), None


# ---------------------------------------------------------------- inline Markdown

_INLINE = re.compile(
    r"\*\*(.+?)\*\*|__(.+?)__|(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])|`([^`]+)`|\[([^\]]+)\]\(([^)\s]+)\)"
)


def runs(text: str) -> list[tuple[str, str]]:
    """Text split into (style, text) runs: '', 'b', 'i' or 'code'. Links become 'text (url)'."""
    out: list[tuple[str, str]] = []
    pos = 0
    for m in _INLINE.finditer(text):
        if m.start() > pos:
            out.append(("", text[pos : m.start()]))
        if m.group(1) or m.group(2):
            out.append(("b", m.group(1) or m.group(2)))
        elif m.group(3):
            out.append(("i", m.group(3)))
        elif m.group(4):
            out.append(("code", m.group(4)))
        else:
            out.append(("", f"{m.group(5)} ({m.group(6)})"))
        pos = m.end()
    if pos < len(text):
        out.append(("", text[pos:]))
    return out or [("", "")]


def plain(text: str) -> str:
    """Text without inline Markdown."""
    return "".join(t for _, t in runs(text))


def _display(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:,.2f}"
    if isinstance(v, int) and not isinstance(v, bool):
        return f"{v:,}"
    return "" if v is None else str(v)


def _numeric(v: Any) -> bool:
    """A number, or an amount with its currency: right-aligned in tables."""
    return (isinstance(cell(v, formulas=False), int | float) and not isinstance(v, bool)) or money(v) is not None


# ---------------------------------------------------------------- LibreOffice

_SOFFICE_LOCK = threading.Lock()
PROFILE_DIR = REPO_ROOT / "var" / "cache" / "soffice-profile"
SOFFICE_TIMEOUT_S = 180


def soffice() -> str | None:
    """The LibreOffice executable, if installed (SH_SOFFICE overrides; 'off' disables it)."""
    setting = os.environ.get("SH_SOFFICE", "")
    if setting == "off":
        return None
    return setting or shutil.which("soffice") or shutil.which("libreoffice")


@contextlib.contextmanager
def _profile_lock():
    """One conversion at a time across processes: LibreOffice cannot share a profile."""
    PROFILE_DIR.parent.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows: the thread lock only
        yield
        return
    with open(PROFILE_DIR.parent / "soffice-profile.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _soffice_convert(data: bytes, ext: str, target: str, out_ext: str, timeout_s: int = SOFFICE_TIMEOUT_S) -> bytes:
    """Convert with LibreOffice headless, one file at a time, with one profile kept across runs
    (creating it takes 10 s, or minutes where an antivirus scans every new file; later runs
    take about 2 s). A conversion that overruns is killed with its whole process group, since
    the ``soffice`` launcher is a script and killing it alone leaves LibreOffice running."""
    exe = soffice()
    if not exe:
        raise RuntimeError("LibreOffice is not installed")
    with _SOFFICE_LOCK, _profile_lock(), tempfile.TemporaryDirectory(prefix="sh-render-") as tmp:
        (PROFILE_DIR / ".lock").unlink(missing_ok=True)  # we hold the lock: any LibreOffice lock is stale
        src = Path(tmp, f"file.{ext}")
        src.write_bytes(data)
        out = Path(tmp, "out")
        cmd = [exe, f"-env:UserInstallation={PROFILE_DIR.as_uri()}", "--headless", "--norestore", "--nologo",
               "--convert-to", target, "--outdir", str(out), str(src)]  # fmt: skip
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise RuntimeError(f"LibreOffice took longer than {timeout_s} s") from None
        result = out / f"file.{out_ext}"
        if not result.is_file():
            raise RuntimeError("LibreOffice could not convert the file")
        return result.read_bytes()


def warm() -> None:
    """Create the LibreOffice profile ahead of the first request (the MCP server calls this at start)."""
    if soffice() and not (PROFILE_DIR / "user").is_dir():
        with contextlib.suppress(Exception):
            _soffice_convert(render_txt(Doc(title="warm-up"), Theme()).data, "txt", "pdf", "pdf")


# ---------------------------------------------------------------- Word


def _docx_rtl(paragraph) -> None:
    from docx.oxml import OxmlElement

    paragraph._p.get_or_add_pPr().append(OxmlElement("w:bidi"))
    for r in paragraph.runs:
        r._r.get_or_add_rPr().append(OxmlElement("w:rtl"))


def _docx_runs(paragraph, text: str, *, bold: bool = False, color=None) -> None:
    from docx.shared import Pt

    for style, t in runs(text):
        r = paragraph.add_run(t)
        r.bold = bold or style == "b"
        r.italic = style == "i"
        if style == "code":
            r.font.name = "Courier New"
            r.font.size = Pt(10)
        if color is not None:
            r.font.color.rgb = color
    if is_rtl(text):
        _docx_rtl(paragraph)


def _shade(cell_, hexcode: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hexcode)
    cell_._tc.get_or_add_tcPr().append(shd)


def _docx_table_look(table) -> None:
    """Thin grey rules, room around the text, and a header row repeated on every page."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    props = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{edge}")
        e.set(qn("w:val"), "single")
        e.set(qn("w:sz"), "4")
        e.set(qn("w:color"), "CBD5E1")
        borders.append(e)
    props.append(borders)
    margins = OxmlElement("w:tblCellMar")
    for edge, twips in (("top", 50), ("bottom", 50), ("left", 100), ("right", 100)):
        e = OxmlElement(f"w:{edge}")
        e.set(qn("w:w"), str(twips))
        e.set(qn("w:type"), "dxa")
        margins.append(e)
    props.append(margins)
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    table.rows[0]._tr.get_or_add_trPr().append(header)


def _docx_table(d, t: Table, theme: Theme) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.shared import Pt, RGBColor

    ncols = max([len(t.columns)] + [len(r) for r in t.rows]) or 1
    table = d.add_table(rows=1 + len(t.rows), cols=ncols)
    table.style = "Table Grid"
    _docx_table_look(table)
    if is_rtl(" ".join(t.columns + [str(c) for r in t.rows[:20] for c in r])):
        table._tbl.tblPr.append(OxmlElement("w:bidiVisual"))
    for j in range(ncols):
        c = table.rows[0].cells[j]
        c.text = ""
        _docx_runs(
            c.paragraphs[0], t.columns[j] if j < len(t.columns) else "", bold=True, color=RGBColor.from_string("FFFFFF")
        )
        for r in c.paragraphs[0].runs:
            r.font.size = Pt(10)
        _shade(c, theme.accent)
    for i, row in enumerate(t.rows, start=1):
        for j in range(ncols):
            v = row[j] if j < len(row) else ""
            c = table.rows[i].cells[j]
            c.text = ""
            p = c.paragraphs[0]
            _docx_runs(p, _display(v))
            for r in p.runs:
                r.font.size = Pt(10)
            if _numeric(v):
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            if i % 2 == 0:
                _shade(c, theme.light)


def render_docx(doc: Doc, theme: Theme) -> Rendered:
    """A Word document: title, subtitle and the blocks in order (headings, lists, tables, quotes, code), in
    the theme's colours."""
    import docx
    from docx.shared import Pt, RGBColor

    d = docx.Document()
    d.core_properties.title = plain(doc.title)
    d.core_properties.author = doc.author or "Secure Hermes"
    normal = d.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    for name in ("Title", "Heading 1", "Heading 2", "Heading 3", "Heading 4", "Intense Quote"):
        d.styles[name].font.color.rgb = RGBColor.from_string(theme.dark if name == "Title" else theme.accent)
    d.styles["Subtitle"].font.color.rgb = RGBColor.from_string("64748B")  # not Word's default blue
    if doc.title:
        _docx_runs(d.add_paragraph(style="Title"), doc.title)
    if doc.subtitle:
        _docx_runs(d.add_paragraph(style="Subtitle"), doc.subtitle)
    blocks = blocks_of(doc)
    top = top_heading(blocks)
    for b in blocks:
        if b.kind == "heading":
            _docx_runs(d.add_paragraph(style=f"Heading {min(b.level - top + 1, 4)}"), b.text)
        elif b.kind in ("bullets", "numbered"):
            for item in b.items:
                _docx_runs(d.add_paragraph(style="List Bullet" if b.kind == "bullets" else "List Number"), item)
        elif b.kind == "table" and b.table:
            _docx_table(d, b.table, theme)
            d.add_paragraph()
        elif b.kind == "quote":
            _docx_runs(d.add_paragraph(style="Intense Quote"), b.text)
        elif b.kind == "code":
            p = d.add_paragraph()
            r = p.add_run(b.text)
            r.font.name = "Courier New"
            r.font.size = Pt(9.5)
        elif b.kind == "page_break":
            d.add_page_break()
        else:
            _docx_runs(d.add_paragraph(), b.text)
    buf = io.BytesIO()
    d.save(buf)
    n = len(blocks_of(doc))
    return Rendered(buf.getvalue(), f"{n} block{'s' if n != 1 else ''}")


# ---------------------------------------------------------------- PDF


def _pdf_pages(data: bytes) -> int:
    from pypdf import PdfReader

    return len(PdfReader(io.BytesIO(data)).pages)


def render_pdf(doc: Doc, theme: Theme) -> Rendered:
    """The Word document converted by LibreOffice; without LibreOffice, a simpler reportlab PDF."""
    word = render_docx(doc, theme).data
    warnings: list[str] = []
    if soffice():
        try:
            data = _soffice_convert(word, "docx", "pdf", "pdf")
            n = _pdf_pages(data)
            return Rendered(data, f"{n} page{'s' if n != 1 else ''}")
        except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
            warnings.append(f"LibreOffice failed ({exc}); made a simpler PDF")
    data = _reportlab_pdf(doc, theme)
    if has_arabic(doc.all_text()):
        warnings.append("Arabic needs LibreOffice for a correct PDF; this one may show it unshaped")
    n = _pdf_pages(data)
    return Rendered(data, f"{n} page{'s' if n != 1 else ''}", warnings)


def _reportlab_pdf(doc: Doc, theme: Theme) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import (
        ListFlowable,
        PageBreak,
        Paragraph,
        Preformatted,
        SimpleDocTemplate,
        Spacer,
        TableStyle,
    )
    from reportlab.platypus import Table as RLTable

    ss = getSampleStyleSheet()

    def para(text: str, style) -> Paragraph:
        markup = "".join(
            f"<b>{html.escape(t)}</b>" if s == "b" else f"<i>{html.escape(t)}</i>" if s == "i"
            else f"<font face='Courier'>{html.escape(t)}</font>" if s == "code" else html.escape(t)
            for s, t in runs(text)
        )  # fmt: skip
        return Paragraph(markup, style)

    story: list = []
    if doc.title:
        story.append(para(doc.title, ss["Title"]))
    if doc.subtitle:
        story.append(para(doc.subtitle, ss["Heading3"]))
    blocks = blocks_of(doc)
    top = top_heading(blocks)
    for b in blocks:
        if b.kind == "heading":
            story.append(para(b.text, ss[f"Heading{min(b.level - top + 1, 3)}"]))
        elif b.kind in ("bullets", "numbered"):
            story.append(
                ListFlowable(
                    [para(i, ss["BodyText"]) for i in b.items], bulletType="bullet" if b.kind == "bullets" else "1"
                )
            )
        elif b.kind == "table" and b.table:
            data = [[para(c, ss["BodyText"]) for c in b.table.columns]]
            data += [[para(_display(v), ss["BodyText"]) for v in r] for r in b.table.rows]
            t = RLTable(data, repeatRows=1)
            t.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(f"#{theme.accent}")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ]
                )
            )
            story += [t, Spacer(1, 8)]
        elif b.kind == "code":
            story.append(Preformatted(b.text, ss["Code"]))
        elif b.kind == "page_break":
            story.append(PageBreak())
        else:
            story.append(para(b.text, ss["Italic"] if b.kind == "quote" else ss["BodyText"]))
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, title=plain(doc.title), author=doc.author or "Secure Hermes").build(
        story or [Spacer(1, 1)]
    )
    return buf.getvalue()


# ---------------------------------------------------------------- Excel

_BAD_SHEET = re.compile(r"[\[\]:*?/\\]")


def _sheet_title(name: str, used: set[str]) -> str:
    base = _BAD_SHEET.sub(" ", plain(name)).strip()[:31] or "Sheet"
    title, n = base, 2
    while title.lower() in used:
        title = f"{base[: 31 - len(str(n)) - 1]} {n}"
        n += 1
    used.add(title.lower())
    return title


def _column_format(values: list[Any]) -> str | None:
    nums = [v for v in values if isinstance(v, int | float) and not isinstance(v, bool)]
    formulas = [v for v in values if isinstance(v, str) and v.startswith("=")]
    if not nums or len(nums) + len(formulas) < max(1, len([v for v in values if v not in (None, "")]) // 2):
        return None
    return "#,##0" if all(isinstance(v, int) for v in nums) else "#,##0.00"


def _amounts(body: list[list[Any]]) -> dict[int, set[str]]:
    """Turn restored amounts ("AED 58,405,000") into numbers, in place; each column's currencies."""
    currency: dict[int, set[str]] = {}
    for r in body:
        for j, v in enumerate(r):
            if (m := money(v)) is not None:
                r[j] = m[0]
                currency.setdefault(j, set()).add(m[1])
    return currency


def render_xlsx(doc: Doc, theme: Theme) -> Rendered:
    """An Excel workbook, one sheet per table: styled header row, number formats, column widths, a filter; formulas
    are precomputed with LibreOffice when it is installed."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    wb.properties.title = plain(doc.title) or None
    wb.properties.creator = doc.author or "Secure Hermes"
    used: set[str] = set()
    has_formula = False
    rows_total = 0
    sheets = sheets_of(doc)
    for sh in sheets:
        ws = wb.create_sheet(_sheet_title(sh.name, used))
        ws.append([plain(c) for c in sh.columns])
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor=theme.accent)
            c.alignment = Alignment(vertical="center", wrap_text=True)
        body = [[cell(v, formulas=True) for v in r] for r in sh.rows]
        currency = _amounts(body)
        for r in body:
            ws.append(r)
            has_formula = has_formula or any(isinstance(v, str) and v.startswith("=") for v in r)
        rows_total += len(body)
        ncols = max([len(sh.columns)] + [len(r) for r in body]) if (sh.columns or body) else 0
        for j in range(ncols):
            letter = get_column_letter(j + 1)
            values = [r[j] if j < len(r) else None for r in body]
            name = sh.columns[j] if j < len(sh.columns) else ""
            fmt = sh.number_formats.get(name) or sh.number_formats.get(letter)
            if not fmt and (fmt := _column_format(values)) and len(currency.get(j, ())) == 1:
                unit = next(iter(currency[j]))  # "AED "#,##0, or #,##0" درهم" for an Arabic word
                fmt = f'{fmt}" {unit}"' if is_rtl(unit) else f'"{unit} "{fmt}'
            if fmt:
                for c in ws[letter][1:]:
                    c.number_format = fmt
            width = max([len(_display(v)) for v in values[:500]] + [len(name)] + [6])
            ws.column_dimensions[letter].width = min(width + 2, 60)
        if body and ncols:
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = f"A1:{get_column_letter(ncols)}{len(body) + 1}"
        if is_rtl(" ".join(sh.columns + [str(v) for r in sh.rows[:50] for v in r])):
            ws.sheet_view.rightToLeft = True
    wb.calculation.fullCalcOnLoad = True
    buf = io.BytesIO()
    wb.save(buf)
    data, warnings = buf.getvalue(), []
    if has_formula:
        if soffice():
            try:  # store the computed values next to the formulas, as Excel would
                data = _soffice_convert(data, "xlsx", "xlsx:Calc MS Excel 2007 XML", "xlsx")
            except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
                warnings.append(f"formulas not precomputed ({exc}); Excel computes them on opening")
        else:
            warnings.append("formulas not precomputed (no LibreOffice); Excel computes them on opening")
    summary = f"{len(sheets)} sheet{'s' if len(sheets) != 1 else ''}, {rows_total} row{'s' if rows_total != 1 else ''}"
    return Rendered(data, summary, warnings)


# ---------------------------------------------------------------- PowerPoint


def _rgb(hexcode: str):
    from pptx.dml.color import RGBColor

    return RGBColor.from_string(hexcode)


def _pptx_text(frame, lines: list[str], size: int, color: str, *, bold: bool = False, bullet: bool = False) -> None:
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Pt

    frame.word_wrap = True
    for n, line in enumerate(lines):
        p = frame.paragraphs[0] if n == 0 else frame.add_paragraph()
        rtl = is_rtl(line)
        for style, t in ([("", "•  ")] if bullet else []) + runs(line):
            r = p.add_run()
            r.text = t
            r.font.size = Pt(size)
            r.font.bold = bold or style == "b"
            r.font.italic = style == "i"
            r.font.color.rgb = _rgb(color)
            if style == "code":
                r.font.name = "Courier New"
        p.space_after = Pt(size * 0.5)
        if rtl:
            p.alignment = PP_ALIGN.RIGHT
            p._p.get_or_add_pPr().set("rtl", "1")


def _pptx_table(slide, t: Table, theme: Theme, top, height, width, left) -> None:
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Pt

    ncols = max([len(t.columns)] + [len(r) for r in t.rows]) or 1
    shape = slide.shapes.add_table(1 + len(t.rows), ncols, left, top, width, height)
    tbl = shape.table
    for j in range(ncols):
        c = tbl.cell(0, j)
        c.fill.solid()
        c.fill.fore_color.rgb = _rgb(theme.accent)
        c.text_frame.text = ""
        _pptx_text(c.text_frame, [t.columns[j] if j < len(t.columns) else ""], 14, "FFFFFF", bold=True)
    for i, row in enumerate(t.rows, start=1):
        for j in range(ncols):
            v = row[j] if j < len(row) else ""
            c = tbl.cell(i, j)
            c.fill.solid()
            c.fill.fore_color.rgb = _rgb(theme.light if i % 2 == 0 else "FFFFFF")
            c.text_frame.text = ""
            _pptx_text(c.text_frame, [_display(v)], 12, "222222")
            if _numeric(v):
                for p in c.text_frame.paragraphs:
                    p.alignment = PP_ALIGN.RIGHT
            for p in c.text_frame.paragraphs:
                p.space_after = Pt(0)


def _pptx_slide(prs, s: Slide, theme: Theme, number: int) -> None:
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Emu, Inches, Pt

    W, H = prs.slide_width, prs.slide_height
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    margin = Inches(0.6)
    if s.kind in ("title", "section"):
        bg = slide.background.fill
        bg.solid()
        bg.fore_color.rgb = _rgb(theme.dark if s.kind == "title" else theme.accent)
        box = slide.shapes.add_textbox(margin, Emu(int(H * 0.33)), W - 2 * margin, Inches(1.6))
        _pptx_text(box.text_frame, [s.title], 40 if s.kind == "title" else 34, theme.light, bold=True)
        if s.subtitle:
            sub = slide.shapes.add_textbox(margin, Emu(int(H * 0.33)) + Inches(1.7), W - 2 * margin, Inches(1))
            _pptx_text(sub.text_frame, [s.subtitle], 20, theme.soft if s.kind == "title" else theme.light)
        bar = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE, margin, Emu(int(H * 0.33)) - Inches(0.25), Inches(1.4), Inches(0.08)
        )
        bar.fill.solid()
        bar.fill.fore_color.rgb = _rgb(theme.accent if s.kind == "title" else theme.light)
        bar.line.fill.background()
    else:
        title = slide.shapes.add_textbox(margin, Inches(0.35), W - 2 * margin, Inches(0.9))
        _pptx_text(title.text_frame, [s.title], 28, theme.dark, bold=True)
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, margin, Inches(1.2), Inches(1.2), Inches(0.06))
        bar.fill.solid()
        bar.fill.fore_color.rgb = _rgb(theme.accent)
        bar.line.fill.background()
        top: int = Inches(1.5)  # a Length is an int of EMUs; sums of Lengths are ints
        if s.subtitle:
            sub = slide.shapes.add_textbox(margin, top, W - 2 * margin, Inches(0.6))
            _pptx_text(sub.text_frame, [s.subtitle], 18, theme.accent)
            top += Inches(0.6)
        if s.bullets:
            height = Inches(0.55 * len(s.bullets) + 0.2) if s.table else H - top - Inches(0.8)
            box = slide.shapes.add_textbox(margin, top, W - 2 * margin, height)
            _pptx_text(box.text_frame, s.bullets, 20 if not s.table else 16, "222222", bullet=True)
            top += height
        if s.table:
            rows = len(s.table.rows) + 1
            height = min(H - top - Inches(0.7), Inches(0.4) * rows)
            _pptx_table(slide, s.table, theme, top, height, W - 2 * margin, margin)
    foot = slide.shapes.add_textbox(W - Inches(1.2), H - Inches(0.5), Inches(0.8), Inches(0.3))
    _pptx_text(foot.text_frame, [str(number)], 10, theme.light if s.kind in ("title", "section") else "888888")
    foot.text_frame.paragraphs[0].runs[0].font.size = Pt(10)
    if s.notes:
        slide.notes_slide.notes_text_frame.text = s.notes


def render_pptx(doc: Doc, theme: Theme) -> Rendered:
    """A 16:9 PowerPoint deck of the document's slides; SpecError if there is nothing to put on one."""
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    prs.core_properties.title = plain(doc.title)
    prs.core_properties.author = doc.author or "Secure Hermes"
    slides = slides_of(doc)
    if not slides:
        raise SpecError("nothing to put on slides: give 'slides', or Markdown with headings and bullets")
    for n, s in enumerate(slides, start=1):
        _pptx_slide(prs, s, theme, n)
    buf = io.BytesIO()
    prs.save(buf)
    return Rendered(buf.getvalue(), f"{len(slides)} slide{'s' if len(slides) != 1 else ''}")


# ---------------------------------------------------------------- HTML, Markdown, text, CSV, JSON


def _html_inline(text: str) -> str:
    out = []
    for style, t in runs(text):
        t = html.escape(t)
        out.append({"b": f"<strong>{t}</strong>", "i": f"<em>{t}</em>", "code": f"<code>{t}</code>"}.get(style, t))
    return "".join(out)


def _html_table(t: Table) -> str:
    head = "".join(f"<th>{_html_inline(c)}</th>" for c in t.columns)
    body = "".join(
        "<tr>"
        + "".join(f"<td{' class=num' if _numeric(v) else ''}>{_html_inline(_display(v))}</td>" for v in r)
        + "</tr>"
        for r in t.rows
    )
    return f'<div class="table"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


_CSS = """
:root{--dark:#%(dark)s;--accent:#%(accent)s;--soft:#%(soft)s;--light:#%(light)s}
*{box-sizing:border-box}body{margin:0;font:16px/1.6 system-ui,-apple-system,"Segoe UI",Tahoma,Arial,sans-serif;
color:#1f2933;background:var(--light)}header{background:var(--dark);color:var(--light);padding:48px 8vw 40px}
header h1{margin:0;font-size:2.2em;line-height:1.2}header p{margin:.6em 0 0;color:var(--soft);font-size:1.15em}
main{max-width:960px;margin:0 auto;padding:32px 24px 64px;background:#fff}
h2{color:var(--accent);border-bottom:3px solid var(--soft);padding-bottom:.2em;margin-top:1.8em}h3,h4{color:var(--dark)}
blockquote{margin:1.2em 0;padding:.8em 1.2em;border-inline-start:4px solid var(--accent);background:var(--light)}
pre{background:#0f172a;color:#e2e8f0;padding:14px;border-radius:8px;overflow:auto}code{font-family:ui-monospace,Menlo,monospace}
.table{overflow-x:auto;margin:1em 0}table{border-collapse:collapse;width:100%%;font-size:.95em}
th{background:var(--accent);color:#fff;text-align:start;padding:8px 10px}
td{padding:7px 10px;border-bottom:1px solid #e5e7eb}
tr:nth-child(even) td{background:var(--light)}td.num{text-align:end;font-variant-numeric:tabular-nums}
hr{border:0;border-top:1px dashed #cbd5e1;margin:2em 0}
footer{text-align:center;color:#64748b;font-size:.85em;padding:16px}
@media print{header{padding:24px}main{padding:0}body{background:#fff}}
"""


def render_html(doc: Doc, theme: Theme) -> Rendered:
    """A self-contained HTML page (inline CSS, no scripts), laid out right to left when the text is mostly Arabic."""
    rtl = is_rtl(doc.all_text())
    parts: list[str] = []
    blocks = blocks_of(doc)
    top = top_heading(blocks)
    for b in blocks:
        if b.kind == "heading":
            level = min(b.level - top + 2, 5)
            parts.append(f'<h{level} dir="auto">{_html_inline(b.text)}</h{level}>')
        elif b.kind in ("bullets", "numbered"):
            tag = "ul" if b.kind == "bullets" else "ol"
            parts.append(f"<{tag}>" + "".join(f'<li dir="auto">{_html_inline(i)}</li>' for i in b.items) + f"</{tag}>")
        elif b.kind == "table" and b.table:
            parts.append(_html_table(b.table))
        elif b.kind == "quote":
            parts.append(f'<blockquote dir="auto">{_html_inline(b.text)}</blockquote>')
        elif b.kind == "code":
            parts.append(f"<pre><code>{html.escape(b.text)}</code></pre>")
        elif b.kind == "page_break":
            parts.append("<hr>")
        else:
            parts.append(f'<p dir="auto">{_html_inline(b.text)}</p>')
    title = html.escape(plain(doc.title) or "Document")
    header = ""
    if doc.title or doc.subtitle:
        header = (
            f"<header><h1>{_html_inline(doc.title)}</h1>"
            + (f"<p>{_html_inline(doc.subtitle)}</p>" if doc.subtitle else "")
            + "</header>"
        )
    page = (
        f'<!doctype html>\n<html lang="{"ar" if rtl else "en"}" dir="{"rtl" if rtl else "ltr"}">'
        '<head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>'
        f"<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        f"<style>{_CSS % theme.__dict__}</style></head><body>{header}<main>{''.join(parts)}</main>"
        f"<footer>Made with Secure Hermes</footer></body></html>\n"
    )
    return Rendered(page.encode("utf-8"), f"{len(parts)} section{'s' if len(parts) != 1 else ''}")


def to_markdown(doc: Doc) -> str:
    """The document as Markdown: title, subtitle, then each block, tables as pipe tables."""
    lines: list[str] = []
    if doc.title:
        lines += [f"# {doc.title}", ""]
    if doc.subtitle:
        lines += [f"*{doc.subtitle}*", ""]
    for b in blocks_of(doc):
        if b.kind == "heading":
            lines += ["#" * min(b.level, 6) + " " + b.text, ""]
        elif b.kind == "bullets":
            lines += [f"- {i}" for i in b.items] + [""]
        elif b.kind == "numbered":
            lines += [f"{n}. {i}" for n, i in enumerate(b.items, start=1)] + [""]
        elif b.kind == "table" and b.table:
            esc = lambda v: _display(v).replace("|", "\\|").replace("\n", " ")  # noqa: E731
            lines += ["| " + " | ".join(esc(c) for c in b.table.columns) + " |",
                      "|" + "|".join("---" for _ in b.table.columns) + "|"]  # fmt: skip
            lines += ["| " + " | ".join(esc(v) for v in r) + " |" for r in b.table.rows] + [""]
        elif b.kind == "quote":
            lines += [f"> {b.text}", ""]
        elif b.kind == "code":
            lines += ["```", b.text, "```", ""]
        elif b.kind == "page_break":
            lines += ["---", ""]
        else:
            lines += [b.text, ""]
    return "\n".join(lines).rstrip() + "\n"


def render_md(doc: Doc, theme: Theme) -> Rendered:
    """The document as a Markdown file."""
    text = to_markdown(doc)
    return Rendered(text.encode("utf-8"), f"{len(text.splitlines())} lines")


def render_txt(doc: Doc, theme: Theme) -> Rendered:
    """The document as plain text: its Markdown without the heading, quote and inline marks."""
    text = "\n".join(plain(re.sub(r"^#+\s+|^>\s+", "", ln)) for ln in to_markdown(doc).splitlines()) + "\n"
    return Rendered(text.encode("utf-8"), f"{len(text.splitlines())} lines")


def _csv_safe(v: Any) -> str:
    """A cell a spreadsheet will not run: '=', '+', '-', '@' at the start of text get a quote."""
    text = _display(v) if isinstance(v, int | float) and not isinstance(v, bool) else ("" if v is None else str(v))
    if isinstance(v, int | float):
        return str(v)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r") and not re.fullmatch(r"[-+]?\d[\d,]*(\.\d+)?", text):
        return "'" + text
    return text


def render_csv(doc: Doc, theme: Theme) -> Rendered:
    """The first table as CSV (UTF-8 with a BOM), with cells a spreadsheet will not run; warns about tables left out
    and formulas written as text."""
    sheets = sheets_of(doc)
    sh: Sheet = sheets[0]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([_csv_safe(c) for c in sh.columns])
    for r in sh.rows:
        w.writerow([_csv_safe(cell(v, formulas=False)) for v in r])
    warnings = (
        [f"a CSV holds one table: wrote '{sh.name}' only ({len(sheets)} were given); use xlsx for all"]
        if len(sheets) > 1
        else []
    )
    if any(isinstance(v, str) and v.startswith("=") for r in sh.rows for v in r):
        warnings.append("formulas are not computed in a CSV; they were written as text (use xlsx)")
    return Rendered(("\ufeff" + buf.getvalue()).encode("utf-8"), f"{len(sh.rows)} rows", warnings)


def render_json(doc: Doc, theme: Theme) -> Rendered:
    """The document as JSON: its tables as lists of row objects and, unless it was given as sheets, its whole
    content as Markdown."""
    tables = [b.table for b in blocks_of(doc) if b.kind == "table" and b.table] if not doc.sheets else []
    out: dict[str, Any] = {"title": plain(doc.title)} if doc.title else {}
    if doc.sheets or tables:
        named = doc.sheets or [Sheet(f"Table {n}", t.columns, t.rows) for n, t in enumerate(tables, 1)]
        out["tables"] = [
            {
                "name": s.name,
                "rows": [dict(zip(s.columns, [cell(v, formulas=False) for v in r], strict=False)) for r in s.rows],
            }
            for s in named
        ]
    if not doc.sheets:  # the whole document as Markdown, tables included, so no text is lost
        out["content"] = to_markdown(doc)
    text = json.dumps(out, ensure_ascii=False, indent=2)
    return Rendered(text.encode("utf-8"), f"{len(out.get('tables', []))} tables" if "tables" in out else "1 document")


RENDERERS = {
    "docx": render_docx,
    "pdf": render_pdf,
    "xlsx": render_xlsx,
    "pptx": render_pptx,
    "html": render_html,
    "md": render_md,
    "csv": render_csv,
    "json": render_json,
    "txt": render_txt,
}


def render(fmt: str, doc: Doc) -> Rendered:
    """The file in ``fmt`` (one of FORMATS), with the theme the spec names."""
    fmt = ALIASES.get(fmt.lower().lstrip("."), fmt.lower().lstrip("."))
    if fmt not in RENDERERS:
        raise SpecError(f"cannot make .{fmt} files; formats: {', '.join(FORMATS)}")
    theme, warning = load_theme(doc.theme)
    out = RENDERERS[fmt](doc, theme)
    if warning:
        out.warnings.insert(0, warning)
    return out


__all__ = ["FORMATS", "Block", "Rendered", "Theme", "load_theme", "plain", "render", "runs"]
