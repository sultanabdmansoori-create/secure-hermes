"""Build synthetic test files of every supported type, in memory. All content is fictitious."""

from __future__ import annotations

import io
import json
import sqlite3
import tarfile
import tempfile
import zipfile
from email.message import EmailMessage
from pathlib import Path

from PIL import Image, ImageDraw

LABEL_GUID = "3f5c2b1a-1111-4c2d-9e8f-123456789abc"
NAME = "Aisha Al Suwaidi"
ORG = "Oryx Gate Facilities"
EID = "784-1990-1234567-6"
IBAN = "AE07 0331 2345 6789 0123 456"
MEMO = f"{NAME} approved the award to {ORG} for AED 58,405,000 on 27 July 2027. Payments to {IBAN}."


def png(text: str = "OFFICIAL SEAL", size=(400, 200)) -> bytes:
    im = Image.new("RGB", size, "white")
    ImageDraw.Draw(im).text((20, 80), text, fill="black")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def jpeg_with_gps() -> bytes:
    im = Image.new("RGB", (300, 300), "white")
    exif = Image.Exif()
    exif[0x8825] = {1: "N", 2: (24.0, 27.0, 0.0), 3: "E", 4: (54.0, 22.0, 0.0)}  # GPS IFD near Abu Dhabi
    exif[0x010F] = "PhoneMaker"
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def _with_msip(data: bytes, label_name: str) -> bytes:
    """Add a Purview (MSIP) label to an OOXML file's docProps/custom.xml."""
    custom = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        f'<property fmtid="{{D5CDD505-2E9C-101B-9397-08002B2CF9AE}}" pid="2" name="MSIP_Label_{LABEL_GUID}_Enabled">'
        "<vt:lpwstr>true</vt:lpwstr></property>"
        f'<property fmtid="{{D5CDD505-2E9C-101B-9397-08002B2CF9AE}}" pid="3" name="MSIP_Label_{LABEL_GUID}_Name">'
        f"<vt:lpwstr>{label_name}</vt:lpwstr></property></Properties>"
    )
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            if item.filename != "docProps/custom.xml":
                dst.writestr(item, src.read(item))
        dst.writestr("docProps/custom.xml", custom)
    return out.getvalue()


def docx(label: str | None = "Confidential", with_image: bool = True) -> bytes:
    from docx import Document
    from docx.shared import Inches

    d = Document()
    d.sections[0].header.paragraphs[0].text = "Coastal Development Authority - internal"
    d.add_heading("Award memo", 1)
    d.add_paragraph(MEMO)
    t = d.add_table(rows=2, cols=3)
    for i, v in enumerate(["Name", "Emirates ID", "Role"]):
        t.cell(0, i).text = v
    for i, v in enumerate([NAME, EID, "Director"]):
        t.cell(1, i).text = v
    if with_image:
        d.add_picture(io.BytesIO(png()), width=Inches(2))
    buf = io.BytesIO()
    d.save(buf)
    return _with_msip(buf.getvalue(), label) if label else buf.getvalue()


def pptx() -> bytes:
    from pptx import Presentation
    from pptx.util import Inches

    p = Presentation()
    s = p.slides.add_slide(p.slide_layouts[1])
    s.shapes.title.text = "Operation Blue Falcon"
    s.placeholders[1].text = f"Vendor: {ORG}"
    rows = s.shapes.add_table(2, 2, Inches(1), Inches(4), Inches(4), Inches(1)).table
    rows.cell(0, 0).text, rows.cell(0, 1).text = "Approver", "IBAN"
    rows.cell(1, 0).text, rows.cell(1, 1).text = NAME, IBAN
    s.shapes.add_picture(io.BytesIO(png("SIGNATURE")), Inches(6), Inches(1))
    s.notes_slide.notes_text_frame.text = f"Call {NAME} before the board meeting."
    buf = io.BytesIO()
    p.save(buf)
    return buf.getvalue()


def xlsx() -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Payments"
    ws.append(["Vendor", "Amount (AED)", "IBAN"])
    ws.append([ORG, 58405000, IBAN])
    hidden = wb.create_sheet("Staff")
    hidden.append(["Name", "Emirates ID"])
    hidden.append([NAME, EID])
    hidden.sheet_state = "hidden"
    buf = io.BytesIO()
    wb.save(buf)
    return _with_msip(buf.getvalue(), "Highly Confidential")


def pdf_text(meta_label: str | None = "Secret") -> bytes:
    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 750, "Award memo")
    c.drawString(72, 730, MEMO[:90])
    c.drawString(72, 710, MEMO[90:])
    c.showPage()
    c.drawString(72, 750, f"Emirates ID on file: {EID}")
    c.save()
    if not meta_label:
        return buf.getvalue()
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(buf.getvalue())))
    w.add_metadata({f"/MSIP_Label_{LABEL_GUID}_Enabled": "true", f"/MSIP_Label_{LABEL_GUID}_Name": meta_label})
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def pdf_scanned() -> bytes:
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawImage(ImageReader(io.BytesIO(png(f"Signed: {NAME}", (600, 200)))), 72, 500, width=400, height=133)
    c.save()
    return buf.getvalue()


def pdf_encrypted() -> bytes:
    from pypdf import PdfReader, PdfWriter

    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_text(None))))
    w.encrypt("s3cret")
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def eml() -> bytes:
    m = EmailMessage()
    m["From"] = f"{NAME} <aisha@cda.gov.example>"
    m["To"] = "procurement@cda.gov.example"
    m["Subject"] = "Award memo for Operation Blue Falcon"
    m["Date"] = "Tue, 27 Jul 2027 09:00:00 +0400"
    m.set_content(f"Please find the memo attached.\nRegards, {NAME}")
    m.add_attachment(
        docx(label="Highly Confidential", with_image=False),
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename="memo.docx",
    )
    return bytes(m)


def sqlite_db() -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "hr.db"
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE staff (name TEXT, emirates_id TEXT, iban TEXT, photo BLOB)")
        con.execute("INSERT INTO staff VALUES (?, ?, ?, ?)", (NAME, EID, IBAN, b"\x89PNG..."))
        con.execute("CREATE VIEW names AS SELECT name FROM staff")
        con.commit()
        con.close()
        return path.read_bytes()


def parquet() -> bytes:
    import pyarrow as pa
    import pyarrow.parquet as pq

    buf = io.BytesIO()
    pq.write_table(pa.table({"name": [NAME], "emirates_id": [EID]}), buf)
    return buf.getvalue()


def epub() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        z.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:'
            'xmlns:container" version="1.0"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type='
            '"application/oebps-package+xml"/></rootfiles></container>',
        )
        z.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf"><manifest>'
            '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest><spine>'
            '<itemref idref="c1"/></spine></package>',
        )
        z.writestr("OEBPS/c1.xhtml", f"<html><body><h1>Chapter 1</h1><p>{MEMO}</p></body></html>")
    return out.getvalue()


def zip_of(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def tar_gz_of(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return out.getvalue()


HTML = (
    f"<!doctype html><html><head><title>Award</title><script>steal()</script><style>p{{}}</style></head><body>"
    f"<p>{MEMO}</p><table><tr><td>{NAME}</td><td>{EID}</td></tr></table><img alt='seal of the authority'>"
    "</body></html>"
).encode()
CSV = f"name,emirates_id,iban\n{NAME},{EID},{IBAN}\n".encode()
JSON = json.dumps({"approver": NAME, "vendor": ORG, "emirates_id": EID}).encode()
XML_BOMB = (
    b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;">]>'
    b"<root>&lol2;</root>"
)
SVG = f'<svg xmlns="http://www.w3.org/2000/svg"><text x="1" y="1">{NAME}</text></svg>'.encode()
EXE = b"MZ\x90\x00" + b"\x00" * 100
RAR = b"Rar!\x1a\x07\x00" + b"\x00" * 50
