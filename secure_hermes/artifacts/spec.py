"""The document model ``make_file`` renders, read from a JSON spec, Markdown or CSV.

One model serves every format: ``blocks`` (headings, paragraphs, lists, tables, quotes, code,
page breaks) for documents and web pages, ``slides`` for decks and ``sheets`` for workbooks. A
format that needs one of them and was given another derives it (a deck from headings, a workbook
from tables), so the agent can write Markdown once and ask for any format.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from typing import Any

MAX_SPEC_CHARS = 2_000_000
MAX_BLOCKS = 3_000
MAX_SLIDES = 80
MAX_SHEETS = 20
MAX_ROWS = 20_000
MAX_COLS = 60
MAX_CELL = 32_000
BULLETS_PER_SLIDE = 7
ROWS_PER_SLIDE = 12

# Spreadsheet functions a formula may use. Anything else is refused, in particular WEBSERVICE,
# FILTERXML, HYPERLINK, INFO, CALL and DDE ("cmd|..."): LibreOffice recalculates the workbook on
# this machine, and Excel again on the reader's, so a formula must not be able to fetch a URL with
# the restored values in it, or run a program.
SAFE_FUNCTIONS = frozenset(
    """ABS AND AVERAGE AVERAGEIF AVERAGEIFS CEILING CHOOSE CONCAT CONCATENATE COUNT COUNTA COUNTBLANK
    COUNTIF COUNTIFS DATE DATEDIF DAY DAYS EDATE EOMONTH EXACT FALSE FIND FLOOR HLOOKUP IF IFERROR IFS
    INDEX INT ISBLANK ISERROR ISNUMBER ISTEXT LARGE LEFT LEN LOWER MATCH MAX MAXIFS MEDIAN MID MIN MINIFS
    MOD MONTH NETWORKDAYS NOT NOW OR PERCENTILE PERCENTRANK POWER PRODUCT PROPER QUARTILE RANK RANK.AVG
    RANK.EQ REPLACE RIGHT ROUND ROUNDDOWN ROUNDUP SEARCH SMALL SQRT STDEV STDEV.P STDEV.S SUBSTITUTE
    SUBTOTAL SUM SUMIF SUMIFS SUMPRODUCT SWITCH TEXT TODAY TRIM TRUE UPPER VALUE VAR VLOOKUP WEEKDAY
    XLOOKUP YEAR""".split()
)
_FUNC = re.compile(r"([A-Za-z][A-Za-z0-9.]*)\s*\(")
_NUMBER = re.compile(r"^-?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?$")
_CURRENCIES = "AED|USD|EUR|GBP|SAR|QAR|KWD|OMR|BHD|EGP|JOD|INR|CNY|JPY|CHF"
_DIRHAM_WORDS = r"درهم|دراهم|د\.إ\.?|[Dd]irhams?|Dhs?"  # written after the number: "68,598,000 درهم"
_MONEY = re.compile(
    rf"^(?:(?P<pre>{_CURRENCIES}|[$€£])\s?)?(?P<num>-?(?:\d{{1,3}}(?:,\d{{3}})+|\d+)(?:\.\d+)?)"
    rf"(?:\s?(?P<post>{_CURRENCIES}|{_DIRHAM_WORDS}))?$"
)
# Arabic-Indic and Persian digits, and the Arabic thousands and decimal separators, read as ASCII.
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٬٫", "01234567890123456789,.")
_ARABIC = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
_LATIN = re.compile(r"[A-Za-z]")


class SpecError(ValueError):
    """The spec cannot be rendered; the message says what to change."""


@dataclass
class Table:
    """A header row and data rows."""

    columns: list[str]
    rows: list[list[Any]]


@dataclass
class Block:
    """One element of a document: a heading, paragraph, list, table, quote, code or page break."""

    kind: str  # heading, paragraph, bullets, numbered, table, quote, code, page_break
    text: str = ""
    level: int = 1
    items: list[str] = field(default_factory=list)
    table: Table | None = None


@dataclass
class Slide:
    """One slide: a title, bullets and/or a table, speaker notes."""

    title: str = ""
    subtitle: str = ""
    bullets: list[str] = field(default_factory=list)
    table: Table | None = None
    notes: str = ""
    kind: str = "content"  # title, section, content


@dataclass
class Sheet:
    """One worksheet: header, rows (cells may be formulas) and optional number formats."""

    name: str
    columns: list[str]
    rows: list[list[Any]]
    number_formats: dict[str, str] = field(default_factory=dict)  # column name or letter -> format


@dataclass
class Doc:
    """What make_file renders: blocks for documents, slides for decks, sheets for workbooks."""

    title: str = ""
    subtitle: str = ""
    author: str = ""
    theme: str = ""
    blocks: list[Block] = field(default_factory=list)
    slides: list[Slide] = field(default_factory=list)
    sheets: list[Sheet] = field(default_factory=list)

    def all_text(self) -> str:
        """Every piece of text in the document (to choose the writing direction)."""
        parts = [self.title, self.subtitle]
        for b in self.blocks:
            parts += [b.text, *b.items]
            if b.table:
                parts += b.table.columns + [str(c) for r in b.table.rows for c in r]
        for s in self.slides:
            parts += [s.title, s.subtitle, *s.bullets, s.notes]
        for sh in self.sheets:
            parts += sh.columns + [str(c) for r in sh.rows for c in r]
        return "\n".join(p for p in parts if p)


def has_arabic(text: str) -> bool:
    """Any Arabic script at all (a font must shape it)."""
    return bool(_ARABIC.search(text))


def is_rtl(text: str) -> bool:
    """Mostly Arabic script: lay it out right to left."""
    arabic = len(_ARABIC.findall(text))
    return arabic > 0 and arabic >= len(_LATIN.findall(text))


def check_formula(value: str) -> str:
    """A formula that uses only safe functions and no external reference, else SpecError."""
    body = value[1:]
    if any(bad in body for bad in ("://", "[", "|", "\\\\")) or re.search(r"(?i)\bfile:", body):
        raise SpecError(
            f"the formula {value!r} refers to something outside the workbook; only cell formulas are allowed"
        )
    for name in _FUNC.findall(body):
        if name.upper() not in SAFE_FUNCTIONS:
            raise SpecError(
                f"the formula {value!r} uses {name.upper()}, which is not allowed here. Allowed: "
                "SUM, AVERAGE, MIN, MAX, COUNT, IF, IFERROR, ROUND, SUMIF(S), COUNTIF(S), VLOOKUP, XLOOKUP, "
                "INDEX, MATCH, RANK, TEXT, CONCAT and similar cell functions"
            )
    return value


def cell(value: Any, *, formulas: bool) -> Any:
    """A cell value: numbers stay numbers, '58,405,000' becomes a number, '=...' a checked formula."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int | float):
        return value
    text = str(value)[:MAX_CELL]
    if formulas and text.startswith("="):
        return check_formula(text)
    if _NUMBER.match(text.strip()):
        n = text.strip().replace(",", "")
        return float(n) if "." in n else int(n)
    return text


def money(value: Any) -> tuple[int | float, str] | None:
    """An amount with its currency ('AED 58,405,000' -> (58405000, 'AED')), else None. Restored
    amounts arrive as such text; a workbook stores them as numbers so formulas can add them."""
    if not isinstance(value, str) or not (m := _MONEY.match(value.strip().translate(_DIGITS))):
        return None
    if bool(m["pre"]) == bool(m["post"]):
        return None  # a plain number, or a currency on both sides
    n = m["num"].replace(",", "")
    unit = m["pre"] or m["post"]
    if re.fullmatch(r"[Dd]irhams?|Dhs?", unit):
        unit = "AED"
    elif _ARABIC.search(unit):
        unit = "درهم"  # an Arabic sheet keeps its own word; the format puts it after the number
    return (float(n) if "." in n else int(n)), unit


# ---------------------------------------------------------------- reading a spec


def from_any(spec: Any = None, source_text: str | None = None, source_kind: str = "") -> Doc:
    """The document from a JSON spec (object or string), or from a source file's text."""
    if source_text is not None:
        if source_kind == "csv":
            return Doc(sheets=[from_csv(source_text)])
        if source_kind == "json":
            return from_json(_loads(source_text))
        return from_markdown(source_text)
    if spec is None or spec == "" or spec == {}:
        raise SpecError("give 'spec' (the content) or 'source' (a Markdown or CSV file in your folder)")
    if isinstance(spec, str):
        if len(spec) > MAX_SPEC_CHARS:
            raise SpecError("the spec is too long")
        text = spec.strip()
        return from_json(_loads(text)) if text.startswith("{") else from_markdown(text)
    if isinstance(spec, dict):
        return from_json(spec)
    raise SpecError("'spec' must be an object (title, blocks / slides / sheets, or markdown)")


def _loads(text: str) -> dict:
    if len(text) > MAX_SPEC_CHARS:
        raise SpecError("the spec is too long")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SpecError(f"the spec is not valid JSON ({exc.msg} at character {exc.pos})") from exc
    if not isinstance(data, dict):
        raise SpecError("the spec must be a JSON object")
    return data


def _str(value: Any, limit: int = MAX_CELL) -> str:
    return "" if value is None else str(value)[:limit]


def _table(data: Any, where: str) -> Table:
    if not isinstance(data, dict):
        raise SpecError(f"{where}: a table is an object with 'columns' and 'rows'")
    columns = [_str(c, 300) for c in (data.get("columns") or data.get("headers") or [])][:MAX_COLS]
    rows_in = data.get("rows") or []
    if not isinstance(rows_in, list):
        raise SpecError(f"{where}: 'rows' must be a list of rows")
    rows: list[list[Any]] = []
    for r in rows_in[:MAX_ROWS]:
        if isinstance(r, dict):
            r = [r.get(c) for c in columns] if columns else list(r.values())
        if not isinstance(r, list):
            r = [r]
        rows.append(r[:MAX_COLS])
    if not columns and rows:
        columns, rows = [_str(c, 300) for c in rows[0]], rows[1:]
    return Table(columns, rows)


def from_json(data: dict) -> Doc:
    """A Doc from the spec object; unknown keys are ignored, wrong shapes are explained."""
    doc = Doc(
        title=_str(data.get("title"), 500),
        subtitle=_str(data.get("subtitle"), 500),
        author=_str(data.get("author"), 200),
        theme=_str(data.get("theme"), 60),
    )
    md = data.get("markdown") or data.get("content")
    if isinstance(md, str) and md.strip():
        parsed = from_markdown(md)
        doc.blocks = parsed.blocks
        if not doc.title:
            doc.title = parsed.title
        elif parsed.title and parsed.title != doc.title:
            doc.blocks.insert(0, Block("heading", parsed.title, level=1))
    for i, b in enumerate((data.get("blocks") or [])[:MAX_BLOCKS]):
        doc.blocks.append(_block(b, f"blocks[{i}]"))
    for i, s in enumerate((data.get("slides") or [])[:MAX_SLIDES]):
        if not isinstance(s, dict):
            raise SpecError(f"slides[{i}] must be an object (title, bullets, table, notes)")
        bullets = s.get("bullets") or s.get("points") or []
        doc.slides.append(
            Slide(
                title=_str(s.get("title"), 300),
                subtitle=_str(s.get("subtitle"), 300),
                bullets=[_str(x, 1000) for x in (bullets if isinstance(bullets, list) else [bullets])][:40],
                table=_table(s["table"], f"slides[{i}].table") if s.get("table") else None,
                notes=_str(s.get("notes"), 5000),
                kind=str(s["layout"]) if s.get("layout") in ("title", "section", "content") else "content",
            )
        )
    for i, sh in enumerate((data.get("sheets") or [])[:MAX_SHEETS]):
        if not isinstance(sh, dict):
            raise SpecError(f"sheets[{i}] must be an object (name, columns, rows)")
        t = _table(sh, f"sheets[{i}]")
        formats = sh.get("number_formats") or {}
        doc.sheets.append(
            Sheet(
                name=_str(sh.get("name"), 31) or f"Sheet{i + 1}",
                columns=t.columns,
                rows=t.rows,
                number_formats={str(k): str(v)[:40] for k, v in formats.items()} if isinstance(formats, dict) else {},
            )
        )
    if not (doc.blocks or doc.slides or doc.sheets or doc.title):
        raise SpecError("the spec is empty: give 'markdown', 'blocks', 'slides' or 'sheets'")
    return doc


def _block(b: Any, where: str) -> Block:
    if isinstance(b, str):
        return Block("paragraph", _str(b))
    if not isinstance(b, dict):
        raise SpecError(f"{where} must be an object with a 'type'")
    kind = str(b.get("type") or "paragraph").lower()
    if kind in ("heading", "title", "h1", "h2", "h3"):
        level = {"h1": 1, "h2": 2, "h3": 3, "title": 1}.get(kind, b.get("level") or 1)
        return Block("heading", _str(b.get("text"), 500), level=max(1, min(int(level), 4)))
    if kind in ("bullets", "list", "numbered"):
        items = b.get("items") or []
        ordered = kind == "numbered" or bool(b.get("ordered"))
        return Block("numbered" if ordered else "bullets", items=[_str(x, 2000) for x in items][:500])
    if kind == "table":
        return Block("table", table=_table(b, where))
    if kind in ("quote", "code", "paragraph", "note"):
        return Block("quote" if kind == "note" else kind, _str(b.get("text")))
    if kind in ("page_break", "pagebreak", "break"):
        return Block("page_break")
    raise SpecError(
        f"{where}: unknown block type {kind!r} (heading, paragraph, bullets, numbered, table, quote, code, page_break)"
    )


# ---------------------------------------------------------------- Markdown and CSV

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^\s*[-*+•]\s+(.*)$")
_NUMBERED = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_RULE = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def from_markdown(text: str) -> Doc:  # noqa: C901 - one pass over the lines, one branch per Markdown form
    """Headings, paragraphs, bullet and numbered lists, pipe tables, quotes, code fences and
    horizontal rules (page breaks; slide breaks in a deck). The first level-1 heading is the title."""
    if len(text) > MAX_SPEC_CHARS:
        raise SpecError("the Markdown is too long")
    doc = Doc()
    lines = text.replace("\r\n", "\n").split("\n")
    para: list[str] = []
    i = 0

    def flush() -> None:
        if para:
            doc.blocks.append(Block("paragraph", " ".join(p.strip() for p in para)))
            para.clear()

    while i < len(lines) and len(doc.blocks) < MAX_BLOCKS:
        line = lines[i]
        if line.strip().startswith("```"):
            flush()
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            doc.blocks.append(Block("code", "\n".join(code)))
        elif m := _HEADING.match(line):
            flush()
            level, title = len(m.group(1)), m.group(2)
            if level == 1 and not doc.title and not doc.blocks:
                doc.title = title
            else:
                doc.blocks.append(Block("heading", title, level=min(level, 4)))
        elif _RULE.match(line):
            flush()
            doc.blocks.append(Block("page_break"))
        elif "|" in line and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]):
            flush()
            columns = _cells(line)
            i += 2
            rows = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_cells(lines[i])[: len(columns)])
                i += 1
            doc.blocks.append(Block("table", table=Table(columns, rows[:MAX_ROWS])))
            continue
        elif (mb := _BULLET.match(line)) or _NUMBERED.match(line):
            flush()
            kind = "bullets" if mb else "numbered"
            pattern = _BULLET if mb else _NUMBERED
            items = []
            while i < len(lines) and (m2 := pattern.match(lines[i])):
                items.append(m2.group(1).strip())
                i += 1
            doc.blocks.append(Block(kind, items=items))
            continue
        elif line.startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].startswith(">"):
                quote.append(lines[i].lstrip(">").strip())
                i += 1
            doc.blocks.append(Block("quote", " ".join(quote)))
            continue
        elif not line.strip():
            flush()
        else:
            para.append(line)
        i += 1
    flush()
    return doc


def from_csv(text: str, name: str = "Data") -> Sheet:
    """The first sheet of a workbook from CSV text; the first row is the header."""
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if not rows:
        raise SpecError("the CSV is empty")
    return Sheet(name, [c[:300] for c in rows[0][:MAX_COLS]], [r[:MAX_COLS] for r in rows[1 : MAX_ROWS + 1]])


# ---------------------------------------------------------------- one model, every format


def top_heading(blocks: list[Block]) -> int:
    """The highest heading level used (1 for '#'), so renderers can start their headings there."""
    return min((b.level for b in blocks if b.kind == "heading"), default=1)


def blocks_of(doc: Doc) -> list[Block]:
    """The document's blocks; from its slides and sheets when it has none."""
    if doc.blocks:
        return doc.blocks
    out: list[Block] = []
    for s in doc.slides:
        if s.title:
            out.append(Block("heading", s.title, level=1 if s.kind in ("title", "section") else 2))
        if s.subtitle:
            out.append(Block("paragraph", s.subtitle))
        if s.bullets:
            out.append(Block("bullets", items=s.bullets))
        if s.table:
            out.append(Block("table", table=s.table))
    for sh in doc.sheets:
        if len(doc.sheets) > 1:
            out.append(Block("heading", sh.name, level=2))
        out.append(Block("table", table=Table(sh.columns, sh.rows)))
    return out


def slides_of(doc: Doc) -> list[Slide]:  # noqa: C901 - one pass, one branch per block kind
    """The deck: the spec's slides, else a title slide and one slide per heading, split so that no
    slide holds more than seven bullets or twelve table rows."""
    if doc.slides:
        slides = list(doc.slides)
    else:
        slides = []
        if doc.title:
            slides.append(Slide(doc.title, doc.subtitle, kind="title"))
        cur: Slide | None = None
        for b in blocks_of(doc):
            if b.kind == "heading":
                cur = Slide(b.text, kind="section" if b.level == 1 and doc.title else "content")
                slides.append(cur)
                continue
            if b.kind == "page_break":
                cur = None
                continue
            if cur is None or (b.kind == "table" and (cur.table or cur.bullets)):
                cur = Slide(cur.title if cur else doc.title)
                slides.append(cur)
            if b.kind == "table":
                cur.table = b.table
            elif b.kind in ("bullets", "numbered"):
                cur.bullets += b.items
            elif b.kind in ("paragraph", "quote"):
                cur.bullets.append(b.text)
            elif b.kind == "code":
                cur.bullets += [ln for ln in b.text.splitlines() if ln.strip()][:BULLETS_PER_SLIDE]
            if cur.kind == "section" and (cur.bullets or cur.table):
                cur.kind = "content"
    out: list[Slide] = []
    for s in slides:
        if len(s.bullets) > BULLETS_PER_SLIDE:
            for n in range(0, len(s.bullets), BULLETS_PER_SLIDE):
                part = s.bullets[n : n + BULLETS_PER_SLIDE]
                title = s.title if n == 0 else f"{s.title} (cont.)"
                out.append(Slide(title, s.subtitle if n == 0 else "", part, None, s.notes if n == 0 else ""))
            if s.table:
                out.append(Slide(f"{s.title} (cont.)", table=s.table))
            continue
        out.append(s)
    final: list[Slide] = []
    for s in out:
        if s.table and len(s.table.rows) > ROWS_PER_SLIDE:
            for n in range(0, len(s.table.rows), ROWS_PER_SLIDE):
                t = Table(s.table.columns, s.table.rows[n : n + ROWS_PER_SLIDE])
                title = s.title if n == 0 else f"{s.title} (cont.)"
                final.append(Slide(title, "", s.bullets if n == 0 else [], t, s.notes if n == 0 else ""))
        else:
            final.append(s)
    return final[:MAX_SLIDES]


def sheets_of(doc: Doc) -> list[Sheet]:
    """The workbook: the spec's sheets, else one sheet per table (named by the heading above it),
    else one sheet with the document's text, one line per row."""
    if doc.sheets:
        return doc.sheets
    sheets: list[Sheet] = []
    heading = ""
    for b in blocks_of(doc):
        if b.kind == "heading":
            heading = b.text
        elif b.kind == "table" and b.table:
            sheets.append(Sheet(heading or f"Table {len(sheets) + 1}", b.table.columns, b.table.rows))
    if sheets:
        return sheets[:MAX_SHEETS]
    lines = [[t] for b in blocks_of(doc) for t in ([b.text] if b.text else b.items) if t]
    return [Sheet(doc.title or "Content", [doc.title or "Content"], lines)]
