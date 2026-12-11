"""Per-format text extraction. Pure functions: bytes in, ``Extracted`` out, no network.

Each extractor keeps reading order and structure that matters for reasoning (tables as rows,
slide and sheet boundaries, speaker notes, headers and footers), lists embedded images for the
vision step, and lists nested files (archive members, e-mail attachments) for recursive
processing. Every size-dependent loop is capped by ``Limits``.
"""

from __future__ import annotations

import csv
import email
import email.policy
import functools
import io
import json
import os
import re
import sqlite3
import struct
import tarfile
import tempfile
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from xml.etree.ElementTree import ParseError as XmlParseError  # the class defusedxml raises too

from .types import AttachmentError, gunzip_limited, is_tar

# Arabic presentation forms (U+FB50-U+FDFF, U+FE70-U+FEFF): shaped glyphs, i.e. a visual-order text layer.
_VISUAL_ARABIC = re.compile("[\ufb50-\ufdff\ufe70-\ufeff]{3,}")


@dataclass(frozen=True)
class Limits:
    """Size caps: bytes, files per upload, pages, images, rows, cells, archive members, media and text."""

    max_bytes: int = 50 * 1024 * 1024
    max_files: int = 10  # per upload request; more are refused, never dropped silently
    max_pages: int = 200
    max_ocr_pages: int = 30
    max_images: int = 20
    max_rows_per_table: int = 500
    max_cells: int = 50_000
    max_db_rows_per_table: int = 50
    max_members: int = 50
    max_unpacked_bytes: int = 200 * 1024 * 1024
    max_media_seconds: int = 900
    max_text_chars: int = 120_000
    min_image_side: int = 64


@dataclass
class Extracted:
    """What an extractor found: text blocks in reading order, labels, marking text, images and nested files."""

    blocks: list[str] = field(default_factory=list)
    pages: int | None = None
    unit: str = ""
    labels: list[tuple[str, str | None, str]] = field(default_factory=list)  # (guid, name, source)
    markings_text: str = ""  # headers, footers, first lines: where classification markings live
    images: list[tuple[str, bytes]] = field(default_factory=list)  # (where, data)
    children: list[tuple[str, bytes]] = field(default_factory=list)  # (name, data)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- shared helpers


def decode_text(data: bytes) -> str:
    """Bytes to text without failing: by BOM (UTF-8, UTF-16), else UTF-8, else Windows-1256 (legacy Arabic)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1256", "replace")  # Arabic Windows code page, the common legacy case


def rows_to_text(rows, limits: Limits, title: str = "") -> tuple[str, bool]:
    """Render rows as tab-separated lines; returns (text, truncated)."""
    lines, cells, truncated = ([title] if title else []), 0, False
    for i, row in enumerate(rows):
        if i >= limits.max_rows_per_table or cells >= limits.max_cells:
            truncated = True
            break
        values = ["" if v is None else str(v).replace("\t", " ").replace("\n", " ") for v in row]
        if any(v.strip() for v in values):
            lines.append("\t".join(values).rstrip())
            cells += len(values)
    return "\n".join(lines), truncated


# What the container libraries raise for damaged bytes: a bad checksum or structure, a stream that
# ends early or does not inflate, a part the format requires that is missing, a compression
# method that is not supported, and XML that does not parse or that defusedxml refuses.
_DAMAGE = (
    zipfile.BadZipFile,
    tarfile.TarError,
    zlib.error,
    struct.error,
    EOFError,
    OSError,  # gzip.BadGzipFile and olefile's errors are OSErrors
    KeyError,
    NotImplementedError,
    XmlParseError,
    ValueError,  # defusedxml's refusals, text that does not decode
)


def _damage_is_unreadable[**P, R](what: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """For an extractor of a container format: a library's error for damaged bytes becomes the
    AttachmentError every other unreadable file gets (422 ``SH_DOC_UNREADABLE``). The raw error
    reached the caller, which handles only AttachmentError (review, 11 Dec)."""

    def decorate(extractor: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(extractor)
        def guarded(*args: P.args, **kwargs: P.kwargs) -> R:
            try:
                return extractor(*args, **kwargs)
            except _DAMAGE as exc:
                raise AttachmentError(422, "SH_DOC_UNREADABLE", f"the {what} is damaged and cannot be read") from exc

        return guarded

    return decorate


def _safe_zip(data: bytes, limits: Limits) -> zipfile.ZipFile:
    """Open a ZIP container after checking for zip bombs (member count, total and ratio)."""
    zf = zipfile.ZipFile(io.BytesIO(data))
    infos = zf.infolist()
    total = sum(i.file_size for i in infos)
    if len(infos) > 20_000 or total > limits.max_unpacked_bytes:
        raise AttachmentError(413, "SH_DOC_TOO_LARGE", "the file expands beyond the size limit (possible zip bomb)")
    for i in infos:
        if i.compress_size and i.file_size / max(i.compress_size, 1) > 1000 and i.file_size > 10_000_000:
            raise AttachmentError(413, "SH_DOC_TOO_LARGE", "the file has a suspicious compression ratio (zip bomb)")
    return zf


def _media_images(zf: zipfile.ZipFile, prefix: str, limits: Limits) -> list[tuple[str, bytes]]:
    out = []
    for name in sorted(zf.namelist()):
        if name.startswith(prefix) and re.search(r"\.(png|jpe?g|gif|bmp|tiff?|webp|emf|wmf)$", name, re.I):
            if name.lower().endswith((".emf", ".wmf")):
                continue  # vector metafiles: no reliable local rasteriser
            out.append((name, zf.read(name)))
            if len(out) >= limits.max_images:
                break
    return out


def msip_labels_from_ooxml(zf: zipfile.ZipFile) -> list[tuple[str, str | None, str]]:
    """Microsoft Purview (MIP/MSIP) labels from docProps/custom.xml and docMetadata/LabelInfo.xml."""
    from defusedxml import ElementTree as SafeET

    labels: dict[str, dict] = {}
    names = set(zf.namelist())
    if "docProps/custom.xml" in names:
        root = SafeET.fromstring(zf.read("docProps/custom.xml"))
        for prop in root:
            name = prop.get("name", "")
            m = re.match(r"MSIP_Label_([0-9a-fA-F-]{36})_(\w+)$", name)
            if m:
                value = "".join(prop.itertext()).strip()
                labels.setdefault(m.group(1).lower(), {})[m.group(2).lower()] = value
    if "docMetadata/LabelInfo.xml" in names:
        root = SafeET.fromstring(zf.read("docMetadata/LabelInfo.xml"))
        for el in root.iter():
            if el.tag.endswith("label") and el.get("id"):
                guid = el.get("id").strip("{}").lower()
                entry = labels.setdefault(guid, {})
                entry.setdefault("enabled", "true" if el.get("enabled") in ("1", "true") else "false")
    return [
        (guid, v.get("name"), "MSIP label") for guid, v in labels.items() if v.get("enabled", "true").lower() == "true"
    ]


# ---------------------------------------------------------------- PDF


def extract_pdf(data: bytes, limits: Limits) -> Extracted:
    """PDF: each page's text, plus labels, embedded images and renders of pages the vision model must read.

    A page with no text layer, or with Arabic stored in visual order, becomes a ``{{SCAN:n}}``
    placeholder and is rendered for the vision step. Raises AttachmentError for a password-protected,
    damaged or too long PDF.
    """
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    ex = Extracted(unit="pages")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise AttachmentError(
                422, "SH_DOC_ENCRYPTED", "the PDF is password-protected. Remove the password and attach it again."
            )
        pages = reader.pages
        n = len(pages)
    except AttachmentError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise AttachmentError(422, "SH_DOC_UNREADABLE", "the PDF is damaged and cannot be read") from exc
    if n > limits.max_pages:
        raise AttachmentError(413, "SH_DOC_TOO_MANY_PAGES", f"the PDF has {n} pages; the limit is {limits.max_pages}")
    ex.pages = n
    ex.labels += _pdf_labels(reader, ex.warnings)
    scanned: list[int] = []
    for i, page in enumerate(pages, start=1):
        try:
            text = (page.extract_text() or "").strip()
        except Exception:  # noqa: BLE001 - one bad page must not sink the document
            text = ""
            ex.warnings.append(f"page {i}: text layer unreadable")
        if len(text) < 20 or _VISUAL_ARABIC.search(text):
            # No text layer, or Arabic stored as shaped glyphs in visual order (common in Arabic
            # PDFs): extraction would come out reversed, so the page is read like a scan.
            if text:
                ex.warnings.append(f"page {i}: Arabic text layer in visual order; read with the vision model")
            scanned.append(i)
            ex.blocks.append(f"--- Page {i} ---\n{{{{SCAN:{i}}}}}")
        else:
            ex.blocks.append(f"--- Page {i} ---\n{text}")
            if i <= 2 or i == n:
                ex.markings_text += "\n" + "\n".join(text.splitlines()[:3] + text.splitlines()[-3:])
            if len(ex.images) < limits.max_images:
                try:
                    for img in page.images:
                        if len(ex.images) >= limits.max_images:
                            break
                        ex.images.append((f"page {i}, {img.name}", img.data))
                except Exception:  # noqa: BLE001 - unsupported image filters are skipped
                    pass
    if scanned:
        _render_scans(data, scanned, ex, limits)
    return ex


def _pdf_labels(reader, warnings: list[str]) -> list[tuple[str, str | None, str]]:
    """Sensitivity labels from the PDF's document info and XMP metadata. A part that cannot be
    read is reported as a warning, so a missed label is visible in the receipt, not silent."""
    found: dict[str, dict] = {}
    try:
        meta = dict(reader.metadata or {})
    except Exception as exc:  # noqa: BLE001 - damaged metadata must not sink the document
        warnings.append(f"document info unreadable ({type(exc).__name__}): a label there would be missed")
        meta = {}
    for key, value in meta.items():
        m = re.match(r"/?MSIP_Label_([0-9a-fA-F-]{36})_(\w+)$", str(key))
        if m:
            found.setdefault(m.group(1).lower(), {})[m.group(2).lower()] = str(value)
        elif str(key).lstrip("/").lower() in ("classification", "security classification", "sensitivity"):
            found.setdefault(f"meta:{key}", {})["name"] = str(value)
    try:
        xmp = reader.xmp_metadata
        raw = xmp.stream.get_data().decode("utf-8", "replace") if xmp is not None else ""
        for guid, name in re.findall(r"MSIP_Label_([0-9a-fA-F-]{36})_Name[^>]*>([^<]+)<", raw):
            found.setdefault(guid.lower(), {})["name"] = name
    except Exception as exc:  # noqa: BLE001 - damaged XMP must not sink the document
        warnings.append(f"XMP metadata unreadable ({type(exc).__name__}): a label there would be missed")
    return [(g, v.get("name"), "PDF metadata") for g, v in found.items() if v.get("enabled", "true").lower() == "true"]


def _render_scans(data: bytes, pages: list[int], ex: Extracted, limits: Limits) -> None:
    """Render image-only pages so the vision step can read them."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        for n, i in enumerate(pages):
            if n >= limits.max_ocr_pages:
                ex.warnings.append(f"only the first {limits.max_ocr_pages} scanned pages were read")
                break
            bitmap = pdf[i - 1].render(scale=3.0)  # about 216 dpi: small Arabic text needs it
            buf = io.BytesIO()
            bitmap.to_pil().save(buf, "PNG")
            ex.images.append((f"SCAN:{i}", buf.getvalue()))
    finally:
        pdf.close()


# ---------------------------------------------------------------- Office Open XML


@_damage_is_unreadable("Word document")
def extract_docx(data: bytes, limits: Limits) -> Extracted:
    """Word document: headers and footers, body paragraphs and tables in order, labels and media images.

    The page count is an estimate (about 3,000 characters a page). Macros are noted, never run.
    """
    from docx import Document
    from docx.oxml.ns import qn

    zf = _safe_zip(data, limits)
    ex = Extracted(unit="pages")
    ex.labels = msip_labels_from_ooxml(zf)
    if "macroEnabled" in zf.read("[Content_Types].xml").decode("utf-8", "replace"):
        ex.warnings.append("macros present: ignored, never run")
    try:
        doc = Document(io.BytesIO(data))
    except Exception as exc:
        raise AttachmentError(422, "SH_DOC_UNREADABLE", "the Word document is damaged and cannot be read") from exc

    def para_text(el) -> str:
        return "".join(t.text or "" for t in el.iter(qn("w:t")))

    for section in doc.sections:
        for part in (section.header, section.footer, section.first_page_header, section.first_page_footer):
            try:
                text = "\n".join(p.text for p in part.paragraphs if p.text.strip())
            except Exception:  # noqa: BLE001 - absent first-page parts
                continue
            if text:
                ex.markings_text += "\n" + text
                ex.blocks.append(f"[Header/footer] {text}")
    body: list[str] = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = para_text(child)
            if text.strip():
                body.append(text)
        elif tag == "tbl":
            rows = [[para_text(tc) for tc in tr.iter(qn("w:tc"))] for tr in child.iter(qn("w:tr"))]
            table, cut = rows_to_text(rows, limits, "[Table]")
            body.append(table)
            if cut:
                ex.warnings.append("a long table was truncated")
    ex.markings_text += "\n" + "\n".join(body[:3] + body[-3:])
    ex.blocks += body
    ex.pages = max(1, round(sum(len(b) for b in body) / 3000)) if body else 1  # estimate: ~3,000 chars a page
    ex.images = _media_images(zf, "word/media/", limits)
    return ex


@_damage_is_unreadable("PowerPoint file")
def extract_pptx(data: bytes, limits: Limits) -> Extracted:
    """PowerPoint deck: each slide's text, tables, chart data and speaker notes, plus labels and pictures."""
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    zf = _safe_zip(data, limits)
    ex = Extracted(unit="slides")
    ex.labels = msip_labels_from_ooxml(zf)
    try:
        prs = Presentation(io.BytesIO(data))
    except Exception as exc:
        raise AttachmentError(422, "SH_DOC_UNREADABLE", "the PowerPoint file is damaged and cannot be read") from exc

    def walk(shapes, out: list[str], where: str):
        for shape in shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                walk(shape.shapes, out, where)
                continue
            if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
                out.append(shape.text_frame.text.strip())
            if getattr(shape, "has_table", False):
                rows = [[c.text for c in r.cells] for r in shape.table.rows]
                out.append(rows_to_text(rows, limits, "[Table]")[0])
            if getattr(shape, "has_chart", False):
                try:
                    chart = shape.chart
                    title = chart.chart_title.text_frame.text if chart.has_title else "chart"
                    cats = list(chart.plots[0].categories) if chart.plots else []
                    series = [f"{s.name}: {list(s.values)}" for s in chart.plots[0].series] if chart.plots else []
                    out.append(f"[Chart] {title}; categories {cats}; " + "; ".join(series))
                except Exception:  # noqa: BLE001
                    out.append("[Chart]")
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE and len(ex.images) < limits.max_images:
                try:
                    ex.images.append((where, shape.image.blob))
                except Exception:  # noqa: BLE001 - linked (not embedded) pictures
                    pass

    for i, slide in enumerate(prs.slides, start=1):
        parts: list[str] = []
        walk(slide.shapes, parts, f"slide {i}")
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            parts.append(f"[Speaker notes] {slide.notes_slide.notes_text_frame.text.strip()}")
        ex.blocks.append(f"--- Slide {i} ---\n" + "\n".join(parts))
        if i == 1:
            ex.markings_text += "\n" + "\n".join(parts[:4])
    ex.pages = len(prs.slides)
    return ex


@_damage_is_unreadable("Excel workbook")
def extract_xlsx(data: bytes, limits: Limits) -> Extracted:
    """Excel workbook: each sheet's cached cell values (not formulas), hidden sheets flagged, labels, media."""
    import openpyxl

    zf = _safe_zip(data, limits)
    ex = Extracted(unit="sheets")
    ex.labels = msip_labels_from_ooxml(zf)
    if "macroEnabled" in zf.read("[Content_Types].xml").decode("utf-8", "replace"):
        ex.warnings.append("macros present: ignored, never run")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise AttachmentError(422, "SH_DOC_UNREADABLE", "the Excel workbook is damaged and cannot be read") from exc
    try:
        for ws in wb.worksheets:
            hidden = getattr(ws, "sheet_state", "visible") != "visible"
            title = f"--- Sheet: {ws.title}{' (hidden)' if hidden else ''} ---"
            text, cut = rows_to_text(ws.iter_rows(values_only=True), limits, title)
            ex.blocks.append(text)
            if cut:
                ex.warnings.append(f"sheet '{ws.title}' was truncated to {limits.max_rows_per_table} rows")
            if hidden:
                ex.warnings.append(f"hidden sheet '{ws.title}' included")
        ex.pages = len(wb.worksheets)
    finally:
        wb.close()
    ex.markings_text = "\n".join(b.splitlines()[1] if len(b.splitlines()) > 1 else "" for b in ex.blocks[:2])
    ex.images = _media_images(zf, "xl/media/", limits)
    return ex


# ---------------------------------------------------------------- books, web, data, text


class _HTMLText(HTMLParser):
    """HTML to text: drops scripts and styles, keeps table rows, image alt text and link text."""

    BLOCK = {
        "p",
        "div",
        "br",
        "li",
        "tr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "section",
        "article",
        "header",
        "footer",
        "table",
        "ul",
        "ol",
        "blockquote",
        "pre",
        "title",
        "dt",
        "dd",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        """Start of an element: scripts and styles begin to be skipped, a block starts a line, a cell gets a
        separator and an image leaves its alt text."""
        if tag in ("script", "style", "noscript", "template", "svg"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")
        elif tag in ("td", "th"):
            self.out.append(" | ")
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt:
                self.out.append(f" [image: {alt}] ")

    def handle_endtag(self, tag):
        """End of an element: skipping stops, and a block ends its line."""
        if tag in ("script", "style", "noscript", "template", "svg") and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        """Text between tags, kept unless it is inside a skipped element."""
        if not self._skip:
            self.out.append(data)

    def text(self) -> str:
        """The collected text, with runs of spaces and of blank lines collapsed."""
        return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t]+", " ", "".join(self.out))).strip()


def html_to_text(markup: str) -> str:
    """Readable text of HTML: scripts and styles dropped, block breaks, table cells and image alt text kept."""
    parser = _HTMLText()
    parser.feed(markup)
    parser.close()
    return parser.text()


def extract_html(data: bytes, limits: Limits) -> Extracted:
    """Web page text; its first three lines serve as marking text."""
    text = html_to_text(decode_text(data))
    return Extracted(blocks=[text], markings_text="\n".join(text.splitlines()[:3]))


def extract_xml(data: bytes, limits: Limits) -> Extracted:
    """XML text content, parsed safely; malformed XML or entity tricks fall back to stripping tags."""
    from defusedxml import ElementTree as SafeET
    from defusedxml.common import DefusedXmlException

    raw = decode_text(data)
    try:
        root = SafeET.fromstring(data)
        text = "\n".join(t.strip() for t in root.itertext() if t.strip())
    except (SafeET.ParseError, DefusedXmlException, ValueError):
        text = re.sub(r"<[^>]+>", " ", raw)  # malformed or entity tricks: strip tags, never expand entities
    return Extracted(blocks=[text])


@_damage_is_unreadable("EPUB file")
def extract_epub(data: bytes, limits: Limits) -> Extracted:
    """EPUB chapters in spine order (file order if the package files are unreadable), plus up to five images."""
    from defusedxml import ElementTree as SafeET

    zf = _safe_zip(data, limits)
    ex = Extracted(unit="chapters")
    names = zf.namelist()
    order: list[str] = []
    try:
        container = SafeET.fromstring(zf.read("META-INF/container.xml"))
        opf_path = next(el.get("full-path") for el in container.iter() if el.tag.endswith("rootfile"))
        opf = SafeET.fromstring(zf.read(opf_path))
        base = os.path.dirname(opf_path)
        manifest = {el.get("id"): el.get("href") for el in opf.iter() if el.tag.endswith("item")}
        order = [
            os.path.normpath(os.path.join(base, manifest[el.get("idref")])).replace("\\", "/")
            for el in opf.iter()
            if el.tag.endswith("itemref") and el.get("idref") in manifest
        ]
    except Exception:  # noqa: BLE001 - fall back to file order
        order = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))
    for href in order:
        if href in names and len(ex.blocks) < limits.max_pages:
            text = html_to_text(decode_text(zf.read(href)))
            if text:
                ex.blocks.append(text)
    ex.pages = len(ex.blocks)
    ex.images = _media_images(zf, "", limits)[: min(5, limits.max_images)]
    return ex


def extract_csv(data: bytes, limits: Limits) -> Extracted:
    """Delimited table as tab-separated rows; the delimiter is sniffed and a long table is truncated."""
    text = decode_text(data)
    try:
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel_tab if text[:5000].count("\t") > text[:5000].count(",") else csv.excel
    rows = csv.reader(io.StringIO(text), dialect)
    table, cut = rows_to_text(rows, limits)
    ex = Extracted(blocks=[table], unit="rows")
    if cut:
        ex.warnings.append(f"the table was truncated to {limits.max_rows_per_table} rows")
    return ex


def extract_json(data: bytes, limits: Limits) -> Extracted:
    """JSON, pretty-printed; a file that does not parse is read as JSON Lines, invalid lines kept as written."""
    text = decode_text(data)
    try:
        parsed = json.loads(text)
        rendered = json.dumps(parsed, ensure_ascii=False, indent=1)
    except json.JSONDecodeError:
        lines = []
        for line in text.splitlines():  # JSON Lines
            try:
                lines.append(json.dumps(json.loads(line), ensure_ascii=False))
            except json.JSONDecodeError:
                lines.append(line)
        rendered = "\n".join(lines)
    return Extracted(blocks=[rendered])


def extract_text(data: bytes, limits: Limits) -> Extracted:
    """Plain text as is; its first and last three lines serve as marking text."""
    text = decode_text(data)
    return Extracted(blocks=[text], markings_text="\n".join(text.splitlines()[:3] + text.splitlines()[-3:]))


# ---------------------------------------------------------------- databases and columnar data


def extract_sqlite(data: bytes, limits: Limits) -> Extracted:
    """Schema plus the first rows of every table and view, from a read-only, immutable copy."""
    ex = Extracted(unit="tables")
    with tempfile.TemporaryDirectory(prefix="sh-db-") as tmp:
        path = os.path.join(tmp, "upload.db")
        with open(path, "wb") as f:
            f.write(data)
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
            con.execute("PRAGMA query_only = ON")
            objects = con.execute(
                "SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','view') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
            ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise AttachmentError(422, "SH_DOC_UNREADABLE", "the database is damaged or encrypted") from exc
        try:
            for name, kind, sql in objects[: limits.max_pages]:
                quoted = '"' + name.replace('"', '""') + '"'
                try:
                    count = con.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
                    cur = con.execute(f"SELECT * FROM {quoted} LIMIT {int(limits.max_db_rows_per_table)}")
                    cols = [d[0] for d in cur.description]
                    rows = [
                        [f"<blob {len(v)} bytes>" if isinstance(v, bytes) else v for v in r] for r in cur.fetchall()
                    ]
                except sqlite3.DatabaseError as exc:
                    ex.warnings.append(f"{kind} '{name}' unreadable: {exc}")
                    continue
                shown = min(count, limits.max_db_rows_per_table)
                title = f"--- {kind.title()}: {name} ({count} rows; first {shown} shown) ---\n[Schema] {sql}"
                ex.blocks.append(rows_to_text([cols, *rows], limits, title)[0])
                if count > shown:
                    ex.warnings.append(f"{kind} '{name}': {count - shown} more rows not included")
        finally:
            con.close()
    ex.pages = len(ex.blocks)
    return ex


def extract_parquet(data: bytes, limits: Limits) -> Extracted:
    """Parquet schema and first rows (``max_db_rows_per_table``); raises AttachmentError if unreadable."""
    import pyarrow.parquet as pq

    try:
        pf = pq.ParquetFile(io.BytesIO(data))
        n = pf.metadata.num_rows
        head = next(pf.iter_batches(batch_size=limits.max_db_rows_per_table), None)
    except Exception as exc:
        raise AttachmentError(422, "SH_DOC_UNREADABLE", "the Parquet file cannot be read") from exc
    cols = pf.schema_arrow.names
    rows = [[r.get(c) for c in cols] for r in head.to_pylist()] if head is not None else []
    title = f"--- Parquet table ({n} rows; first {len(rows)} shown) ---\n[Schema] {pf.schema_arrow}"
    ex = Extracted(blocks=[rows_to_text([cols, *rows], limits, title)[0]], pages=1, unit="tables")
    if n > len(rows):
        ex.warnings.append(f"{n - len(rows)} more rows not included")
    return ex


# ---------------------------------------------------------------- e-mail


def extract_email(data: bytes, limits: Limits) -> Extracted:
    """E-mail (.eml): main headers, the plain or HTML body, and its attachments as nested files."""
    msg = email.message_from_bytes(data, policy=email.policy.default)
    ex = Extracted(unit="messages", pages=1)
    headers = [f"{h}: {msg[h]}" for h in ("From", "To", "Cc", "Date", "Subject") if msg[h]]
    body_part = msg.get_body(preferencelist=("plain", "html"))
    body = ""
    if body_part is not None:
        content = body_part.get_content()
        body = html_to_text(content) if body_part.get_content_type() == "text/html" else content
    ex.blocks = ["\n".join(headers), body.strip()]
    ex.markings_text = "\n".join(headers + body.strip().splitlines()[:3])
    for part in msg.iter_attachments():
        if len(ex.children) >= limits.max_members:
            ex.warnings.append("more attachments than the limit; the rest were skipped")
            break
        payload = part.get_payload(decode=True)  # bytes, or None for an empty or multipart part
        name = part.get_filename() or f"attachment-{len(ex.children) + 1}"
        ex.children.append((name, payload if isinstance(payload, bytes) else b""))
    return ex


@_damage_is_unreadable("Outlook message")
def extract_msg(data: bytes, limits: Limits) -> Extracted:
    """Outlook .msg (OLE compound file): subject, people, date, body, and attachments."""
    import olefile

    ole = olefile.OleFileIO(io.BytesIO(data))
    ex = Extracted(unit="messages", pages=1)

    def prop(prefix: str, code: str) -> str | None:
        for kind, enc in (("001F", "utf-16-le"), ("001E", "cp1252")):
            path = f"{prefix}__substg1.0_{code}{kind}"
            if ole.exists(path):
                return ole.openstream(path).read().decode(enc, "replace").rstrip("\x00")
        return None

    with ole:
        fields = [
            ("From", prop("", "0C1A")),
            ("To", prop("", "0E04")),
            ("Cc", prop("", "0E03")),
            ("Subject", prop("", "0037")),
        ]
        headers_raw = prop("", "007D") or ""
        date = re.search(r"^Date:\s*(.+)$", headers_raw, re.M)
        headers = [f"{k}: {v}" for k, v in fields if v] + ([f"Date: {date.group(1).strip()}"] if date else [])
        body = prop("", "1000") or ""
        if not body.strip() and ole.exists("__substg1.0_10130102"):
            body = html_to_text(decode_text(ole.openstream("__substg1.0_10130102").read()))
        ex.blocks = ["\n".join(headers), body.strip()]
        ex.markings_text = "\n".join(headers + body.strip().splitlines()[:3])
        storages = sorted({e[0] for e in ole.listdir() if e and e[0].startswith("__attach_version1.0_")})
        for st in storages[: limits.max_members]:
            name = prop(st + "/", "3707") or prop(st + "/", "3704") or st
            if ole.exists(f"{st}/__substg1.0_37010102"):
                ex.children.append((name, ole.openstream(f"{st}/__substg1.0_37010102").read()))
    return ex


# ---------------------------------------------------------------- archives


@_damage_is_unreadable("archive")
def extract_archive(kind: str, data: bytes, limits: Limits) -> Extracted:
    """Members of ZIP, TAR and gzip files, for recursive processing. Nothing is written to disk."""
    ex = Extracted(unit="files")
    total = 0
    if kind == "gzip":
        inner = gunzip_limited(data, limits.max_unpacked_bytes)
        if is_tar(inner):
            return extract_archive("tar", inner, limits)
        ex.children.append(("decompressed", inner))
        ex.pages = 1
        return ex
    if kind == "zip":
        zf = _safe_zip(data, limits)
        for info in zf.infolist():
            hidden = info.filename.startswith("__MACOSX/") or os.path.basename(info.filename).startswith(".")
            if info.is_dir() or hidden:
                continue
            if info.flag_bits & 0x1:
                ex.warnings.append(f"{info.filename}: encrypted member skipped")
                continue
            if len(ex.children) >= limits.max_members:
                ex.warnings.append(f"more than {limits.max_members} files; the rest were skipped")
                break
            total += info.file_size
            ex.children.append((info.filename, zf.read(info)))
    else:  # tar
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue  # links, devices and directories are ignored
                if len(ex.children) >= limits.max_members:
                    ex.warnings.append(f"more than {limits.max_members} files; the rest were skipped")
                    break
                total += member.size
                if total > limits.max_unpacked_bytes:
                    raise AttachmentError(413, "SH_DOC_TOO_LARGE", "the archive expands beyond the size limit")
                fh = tf.extractfile(member)  # None only for what isfile() skipped above
                ex.children.append((member.name, fh.read() if fh is not None else b""))
    ex.pages = len(ex.children)
    return ex
