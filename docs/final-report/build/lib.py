"""Word helpers for the final report: styles, inline markup, tables, figures, page fields."""

from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

SERIF, SANS, MONO = "Charter", "Avenir Next", "Menlo"
INK, NAVY, TEAL, GREY, LINE = "1B2430", "10233F", "0B7D6E", "5B6675", "C9D1DB"
GREEN, RED, AMBER = "0B7D4B", "B42318", "9A6700"
PALE, PALE_TEAL, PALE_RED, PALE_AMBER = "F3F6F9", "E6F4F1", "FCEDEA", "FDF4DC"


def rgb(h: str) -> RGBColor:
    """Turn a six-digit hex colour into the library's colour type."""
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def font(run, name: str, size: float | None = None, color: str | None = None, bold=None, italic=None):
    """Set a run's typeface, size, colour and weight (for Latin and complex scripts alike)."""
    run.font.name = name
    rpr = run._element.get_or_add_rPr()
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts")
        rpr.insert(0, rf)
    for k in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rf.set(qn(k), name)
    if size:
        run.font.size = Pt(size)
    if color:
        run.font.color.rgb = rgb(color)
    if bold is not None:
        run.font.bold = bold
    if italic is not None:
        run.font.italic = italic
    return run


TOKEN = re.compile(r"(\*\*.+?\*\*|`[^`]+`|\*[^*\s][^*]*?\*)")


def clean(text: str) -> str:
    """Drop Markdown links and escapes that mean nothing in Word."""
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", text)  # links: keep the text
    return text.replace("\\|", "|").replace("<br/>", " ").replace("<br>", " ")


def inline(par, text: str, size: float, color: str = INK, base: str = SERIF, bold=False):
    """Write text with **bold**, *italic* and `code` into a paragraph."""
    for piece in TOKEN.split(clean(text)):
        if not piece:
            continue
        if piece.startswith("**"):
            font(par.add_run(piece[2:-2]), base, size, color, bold=True)
        elif piece.startswith("`"):
            font(par.add_run(piece[1:-1]), MONO, size * 0.86, color, bold=bold)
        elif piece.startswith("*") and len(piece) > 2:
            font(par.add_run(piece[1:-1]), base, size, color, italic=True, bold=bold)
        else:
            font(par.add_run(piece), base, size, color, bold=bold)
    return par


def spacing(par, before=0.0, after=0.0, line=None, keep=False):
    """Set a paragraph's space before and after, its line height and whether it stays with the next."""
    f = par.paragraph_format
    f.space_before, f.space_after = Pt(before), Pt(after)
    if line:
        f.line_spacing = line
    if keep:
        f.keep_with_next = True
    return par


def shade(cell, fill: str):
    """Fill a table cell with a colour."""
    tcpr = cell._element.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcpr.append(shd)


def cell_margins(cell, top=45, bottom=45, left=80, right=80):
    """Set a cell's inner margins, in twentieths of a point."""
    tcpr = cell._element.get_or_add_tcPr()
    mar = OxmlElement("w:tcMar")
    for k, v in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        e = OxmlElement(f"w:{k}")
        e.set(qn("w:w"), str(v))
        e.set(qn("w:type"), "dxa")
        mar.append(e)
    tcpr.append(mar)


def borders(table, color=LINE, inner_v=False, outer=True):
    """Give a table thin horizontal rules, and optionally vertical ones."""
    tblpr = table._element.tblPr
    b = OxmlElement("w:tblBorders")
    for k in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{k}")
        on = (k == "insideH") or (k in ("top", "bottom") and outer) or (k == "insideV" and inner_v)
        e.set(qn("w:val"), "single" if on else "nil")
        e.set(qn("w:sz"), "4")
        e.set(qn("w:space"), "0")
        e.set(qn("w:color"), color)
        b.append(e)
    tblpr.append(b)


def grid(table, widths_cm: list[float]):
    """Fix the table's width and its columns (Word reads the cells, LibreOffice the grid)."""
    tblpr = table._element.tblPr
    for old in tblpr.findall(qn("w:tblW")):
        tblpr.remove(old)
    w = OxmlElement("w:tblW")
    w.set(qn("w:w"), str(round(sum(widths_cm) * 567)))
    w.set(qn("w:type"), "dxa")
    tblpr.append(w)
    lay = OxmlElement("w:tblLayout")
    lay.set(qn("w:type"), "fixed")
    tblpr.append(lay)
    for col, width in zip(table.columns, widths_cm, strict=True):
        col.width = Cm(width)
    for row in table.rows:
        for cell, width in zip(row.cells, widths_cm, strict=True):
            cell.width = Cm(width)


def row_flags(row, header=False, cant_split=True):
    """Mark a row as a repeating header, and stop it splitting across pages."""
    trpr = row._tr.get_or_add_trPr()
    if header:
        e = OxmlElement("w:tblHeader")
        e.set(qn("w:val"), "true")
        trpr.append(e)
    if cant_split:
        e = OxmlElement("w:cantSplit")
        e.set(qn("w:val"), "true")
        trpr.append(e)


def field(par, code: str, size: float, color: str, name: str = SANS):
    """Insert a Word field such as PAGE."""
    for kind in ("begin", None, "end"):
        r = par.add_run()
        font(r, name, size, color)
        if kind:
            f = OxmlElement("w:fldChar")
            f.set(qn("w:fldCharType"), kind)
            r._element.append(f)
        else:
            t = OxmlElement("w:instrText")
            t.set(qn("xml:space"), "preserve")
            t.text = code
            r._element.append(t)


STATUS_COLOURS = (
    (("not met", "not implemented", "not measurable", "open", "missing"), RED),
    (("partial", "modified", "in part", "except", "option", "simulated", "offline"), AMBER),
    (("met", "completed", "addressed", "pass"), GREEN),
)


def status_colour(text: str) -> str:
    """Choose green, amber or red for a status cell from its words."""
    low = text.lower()
    if low.startswith("met in english") or "not met on" in low or "not in arabic" in low:
        return AMBER
    if low.startswith("addressed") and ("open" in low or "in part" in low):
        return AMBER
    for words, colour in STATUS_COLOURS:
        if any(low.startswith(w) or f" {w}" in f" {low}" for w in words):
            return colour
    return INK


class Report:
    """The document being built, with one method for each kind of block."""

    def __init__(self):
        """Start an A4 document with the report's margins."""
        self.doc = Document()
        s = self.doc.sections[0]
        s.page_width, s.page_height = Cm(21.0), Cm(29.7)
        s.left_margin = s.right_margin = Cm(1.95)
        s.top_margin, s.bottom_margin = Cm(1.9), Cm(1.8)
        s.header_distance, s.footer_distance = Cm(0.9), Cm(0.8)
        self.width = 21.0 - 2 * 1.95
        normal = self.doc.styles["Normal"]
        normal.font.name, normal.font.size = SERIF, Pt(10)
        normal.element.rPr.rFonts.set(qn("w:eastAsia"), SERIF)
        self.body_size, self.figures, self.tables = 10.0, 0, 0

    # --- text ---------------------------------------------------------------------------------
    def h1(self, text: str, new_page=False):
        """Add a section heading with a rule under it."""
        p = self.doc.add_paragraph()
        if new_page:
            p.paragraph_format.page_break_before = True
        spacing(p, before=9, after=3, keep=True)
        font(p.add_run(text), SANS, 14.5, NAVY, bold=True)
        ppr = p._p.get_or_add_pPr()
        bdr = OxmlElement("w:pBdr")
        e = OxmlElement("w:bottom")
        for k, v in (("val", "single"), ("sz", "8"), ("space", "2"), ("color", TEAL)):
            e.set(qn(f"w:{k}"), v)
        bdr.append(e)
        ppr.append(bdr)
        return p

    def h2(self, text: str):
        """Add a subsection heading."""
        p = self.doc.add_paragraph()
        spacing(p, before=5, after=1.5, keep=True)
        font(p.add_run(text), SANS, 10.5, TEAL, bold=True)
        return p

    def p(self, text: str, after=4.0, size=None, color=INK, align=True, keep=False):
        """Add a body paragraph."""
        p = self.doc.add_paragraph()
        spacing(p, after=after, line=1.08, keep=keep)
        if align:
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        inline(p, text, size or self.body_size, color)
        return p

    def lead(self, label: str, text: str, after=4.0):
        """A paragraph that opens with a bold run-in label."""
        return self.p(f"**{label}** {text}", after=after)

    def bullets(self, items: list[str], size=None, after=1.5):
        """Add a bulleted list with hanging indents."""
        for item in items:
            p = self.doc.add_paragraph()
            spacing(p, after=after, line=1.06)
            p.paragraph_format.left_indent = Cm(0.45)
            p.paragraph_format.first_line_indent = Cm(-0.32)
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            font(p.add_run("•\t"), SANS, (size or self.body_size) - 0.5, TEAL, bold=True)
            inline(p, item, size or self.body_size)
        self.doc.paragraphs[-1].paragraph_format.space_after = Pt(4)

    def note(self, text: str, fill=PALE_TEAL, bar=TEAL, size=9.2):
        """Add a shaded box with a bar on its left."""
        t = self.doc.add_table(rows=1, cols=1)
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        c = t.rows[0].cells[0]
        shade(c, fill)
        cell_margins(c, 70, 70, 140, 140)
        tcpr = c._element.get_or_add_tcPr()
        b = OxmlElement("w:tcBorders")
        e = OxmlElement("w:left")
        for k, v in (("val", "single"), ("sz", "24"), ("space", "0"), ("color", bar)):
            e.set(qn(f"w:{k}"), v)
        b.append(e)
        tcpr.append(b)
        par = c.paragraphs[0]
        spacing(par, line=1.06)
        par.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        inline(par, text, size)
        grid(t, [self.width])
        self.gap(4)

    def gap(self, pts: float):
        """Add vertical space."""
        p = self.doc.add_paragraph()
        spacing(p, after=0)
        p.paragraph_format.line_spacing = Pt(pts)
        font(p.add_run(""), SERIF, 1)

    def page_break(self):
        """Start a new page."""
        self.doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    # --- tables -------------------------------------------------------------------------------
    def table(
        self,
        head: list[str],
        rows: list[list[str]],
        widths: list[float],
        size=8.3,
        status: int | None = None,
        caption: str | None = None,
        first_bold=False,
        zebra=True,
        head_fill=NAVY,
        keep=False,
    ):
        """Add a table with a dark header row, optional zebra rows and a coloured status column."""
        if caption:
            self.tables += 1
            p = self.doc.add_paragraph()
            spacing(p, before=2, after=2.5, keep=True)
            font(p.add_run(f"Table {self.tables}. "), SANS, 8.6, NAVY, bold=True)
            inline(p, caption, 8.6, GREY, base=SANS)
        total = sum(widths)
        widths = [w / total * self.width for w in widths]
        t = self.doc.add_table(rows=1, cols=len(head))
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False
        borders(t)
        for i, text in enumerate(head):
            c = t.rows[0].cells[i]
            c.width = Cm(widths[i])
            shade(c, head_fill)
            cell_margins(c, 50, 50)
            spacing(c.paragraphs[0], line=1.0)
            inline(c.paragraphs[0], text, size, "FFFFFF", base=SANS, bold=True)
        row_flags(t.rows[0], header=True)
        for n, row in enumerate(rows):
            r = t.add_row()
            row_flags(r)
            for i, text in enumerate(row):
                c = r.cells[i]
                c.width = Cm(widths[i])
                cell_margins(c)
                if zebra and n % 2 == 1:
                    shade(c, PALE)
                par = c.paragraphs[0]
                spacing(par, line=1.03)
                if status is not None and i == status:
                    inline(par, text.replace("**", ""), size, status_colour(text), base=SANS, bold=True)
                elif first_bold and i == 0:
                    inline(par, text.replace("**", ""), size, NAVY, base=SANS, bold=True)
                else:
                    inline(par, text, size)
        grid(t, widths)
        for row in t.rows[:2]:  # the header row never ends a page alone
            for c in row.cells:
                for par in c.paragraphs:
                    par.paragraph_format.keep_with_next = True
        if keep:  # hold the table on one page: every row but the last stays with the next
            for row in t.rows[:-1]:
                for c in row.cells:
                    for par in c.paragraphs:
                        par.paragraph_format.keep_with_next = True
        self.gap(5)
        return t

    def tiles(self, items: list[tuple[str, str, str]], per_row=3):
        """Result tiles: (figure, what it is, status word)."""
        rows = [items[i : i + per_row] for i in range(0, len(items), per_row)]
        t = self.doc.add_table(rows=len(rows), cols=per_row)
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False
        tblpr = t._element.tblPr
        sp = OxmlElement("w:tblCellSpacing")
        sp.set(qn("w:w"), "60")
        sp.set(qn("w:type"), "dxa")
        tblpr.append(sp)
        for r, group in enumerate(rows):
            for i, (big, what, state) in enumerate(group):
                c = t.rows[r].cells[i]
                c.width = Cm(self.width / per_row)
                bad = state.lower().startswith("not")
                shade(c, PALE_RED if bad else PALE_TEAL)
                cell_margins(c, 110, 110, 150, 120)
                p = c.paragraphs[0]
                spacing(p, line=1.0)
                font(p.add_run(big), SANS, 17, RED if bad else TEAL, bold=True)
                p2 = c.add_paragraph()
                spacing(p2, before=1, line=1.03)
                inline(p2, what, 8.4, INK, base=SANS)
                p3 = c.add_paragraph()
                spacing(p3, before=2, line=1.0)
                font(p3.add_run(state.upper()), SANS, 7.2, RED if bad else GREEN, bold=True)
        grid(t, [(self.width - 0.25) / per_row] * per_row)
        self.gap(6)

    # --- figures ------------------------------------------------------------------------------
    def figure(self, path: Path, width_cm: float, caption: str, label: str | None = None):
        """Add a centred picture with its caption."""
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        spacing(p, before=2, after=2, keep=True)
        p.add_run().add_picture(str(path), width=Cm(width_cm))
        self.figures += 1
        c = self.doc.add_paragraph()
        c.alignment = WD_ALIGN_PARAGRAPH.CENTER
        spacing(c, after=6)
        font(c.add_run(f"{label or 'Figure ' + str(self.figures)}. "), SANS, 8.6, NAVY, bold=True)
        inline(c, caption, 8.6, GREY, base=SANS)

    # --- page furniture -----------------------------------------------------------------------
    def new_section(self, restart_at: int | None = None):
        """Start a new section on a new page, optionally restarting the page numbers."""
        s = self.doc.add_section(WD_SECTION.NEW_PAGE)
        for old in s._sectPr.findall(qn("w:pgNumType")):  # a new section copies the one before it
            s._sectPr.remove(old)
        if restart_at is not None:
            pg = OxmlElement("w:pgNumType")
            pg.set(qn("w:start"), str(restart_at))
            s._sectPr.append(pg)
        return s

    def furniture(self, section, left: str, right: str, numbered=True):
        """Write a section's running header and its footer with the page number."""
        section.header.is_linked_to_previous = False
        section.footer.is_linked_to_previous = False
        from docx.enum.text import WD_TAB_ALIGNMENT
        from docx.shared import Twips

        h = section.header.paragraphs[0]
        h.text = ""
        spacing(h)
        font(h.add_run(left), SANS, 7.8, GREY)
        for par in (h, section.footer.paragraphs[0]):
            for old in (4320, 4680, 8640, 9360):  # the template's own centre and right stops
                par.paragraph_format.tab_stops.add_tab_stop(Twips(old), WD_TAB_ALIGNMENT.CLEAR)
        tabs = h.paragraph_format.tab_stops
        tabs.add_tab_stop(Cm(self.width), WD_TAB_ALIGNMENT.RIGHT)
        font(h.add_run("\t" + right), SANS, 7.8, GREY)
        f = section.footer.paragraphs[0]
        f.text = ""
        f.paragraph_format.tab_stops.add_tab_stop(Cm(self.width), WD_TAB_ALIGNMENT.RIGHT)
        font(f.add_run("Sultan Almansoori · MBZUAI, AI in Production · 12 December 2026"), SANS, 7.8, GREY)
        if numbered:
            font(f.add_run("\t"), SANS, 7.8, GREY)
            field(f, "PAGE", 8.4, NAVY)

    def blank_furniture(self, section):
        """Give a section an empty header and footer (the cover)."""
        section.header.is_linked_to_previous = False
        section.footer.is_linked_to_previous = False
        section.header.paragraphs[0].text = ""
        section.footer.paragraphs[0].text = ""


# --- reading tables out of the repository's Markdown --------------------------------------------
def md_table(path: Path, after: str, nth: int = 0) -> tuple[list[str], list[list[str]]]:
    """The nth pipe table after the first line that starts with `after`."""
    lines = path.read_text(encoding="utf-8").split("\n")
    start = next(i for i, line in enumerate(lines) if line.startswith(after))
    found = -1
    i = start
    while i < len(lines):
        if lines[i].startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|\s*$", lines[i + 1]):
            found += 1
            j = i + 2
            while j < len(lines) and lines[j].startswith("|"):
                j += 1
            if found == nth:
                cells = lambda s: [c.strip() for c in re.split(r"(?<!\\)\|", s.strip().strip("|"))]  # noqa: E731
                return cells(lines[i]), [cells(r) for r in lines[i + 2 : j]]
            i = j
        else:
            i += 1
    raise LookupError(f"{path}: no table {nth} after {after!r}")


def auto_widths(head: list[str], rows: list[list[str]], floor=0.09, cap=90) -> list[float]:
    """Share a table's width among its columns by the length of their text."""
    out = []
    for c in range(len(head)):
        cells = sorted(len(re.sub(r"[`*]", "", r[c])) if c < len(r) else 0 for r in rows) or [6]
        out.append(max(8, min(cells[int(0.8 * (len(cells) - 1))], cap), len(head[c]) * 0.8))
    total = sum(out)
    out = [max(w / total, floor) for w in out]
    return out
