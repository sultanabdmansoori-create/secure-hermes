"""Attachments: every file type in, labelled text out, masked before egress (FR2, ADR-17)."""

from __future__ import annotations

import base64
import gzip
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import zipfile

import pytest
from PIL import Image

from secure_hermes.attachments.runtime import build as build_runtime
from secure_hermes.attachments.service import DocumentService, render
from secure_hermes.attachments.types import AttachmentError, sniff
from secure_hermes.attachments.vision import ImageText, normalise_image
from secure_hermes.levels import Level
from secure_hermes.policy import Policy

from . import fixtures_files as F
from .conftest import GATEWAY_KEY, chat, headers


class FakeReader:
    """Deterministic stand-in for the local vision model."""

    def __init__(self):
        self.calls = 0
        self.fail = False

    async def read(self, data: bytes) -> ImageText:
        self.calls += 1
        if self.fail:
            from secure_hermes.attachments.vision import ImageUnreadable

            raise ImageUnreadable("down")
        return ImageText(
            text=f"Signed by {F.NAME}",
            description="A signed letter with an official seal.",
            elements={"signatures": True, "stamps_or_seals": True, "faces": False},
        )

    async def aclose(self):
        pass


@pytest.fixture
def service(settings):
    return DocumentService(Policy(settings.policy_path), FakeReader())


@pytest.mark.parametrize(
    "name, data, kind",
    [
        ("memo.docx", F.docx(), "docx"),
        ("deck.pptx", F.pptx(), "pptx"),
        ("book.xlsx", F.xlsx(), "xlsx"),
        ("memo.pdf", F.pdf_text(), "pdf"),
        ("mail.eml", F.eml(), "email"),
        ("hr.db", F.sqlite_db(), "sqlite"),
        ("t.parquet", F.parquet(), "parquet"),
        ("b.epub", F.epub(), "epub"),
        ("p.html", F.HTML, "html"),
        ("t.csv", F.CSV, "csv"),
        ("d.json", F.JSON, "json"),
        ("x.svg", F.SVG, "xml"),
        ("s.png", F.png(), "image"),
        ("p.jpg", F.jpeg_with_gps(), "image"),
        ("a.zip", F.zip_of({"m.docx": F.docx()}), "zip"),
        ("a.tgz", F.tar_gz_of({"m.csv": F.CSV}), "gzip"),
        ("notes.txt", b"plain notes", "text"),
        ("renamed.txt", F.pdf_text(), "pdf"),  # detected by content, not by name
    ],
)
def test_sniff_by_content(name, data, kind):
    assert sniff(name, data) == kind


@pytest.mark.parametrize(
    "name, data, code",
    [
        ("setup.exe", F.EXE, "SH_DOC_TYPE_REFUSED"),
        ("a.rar", F.RAR, "SH_DOC_TYPE_REFUSED"),
        ("empty.pdf", b"", "SH_DOC_EMPTY"),
        ("bad.docx", b"PK\x03\x04garbage", "SH_DOC_UNREADABLE"),
    ],
)
def test_refused_types(name, data, code):
    with pytest.raises(AttachmentError) as e:
        sniff(name, data)
    assert e.value.code == code


async def test_docx_text_tables_header_label_and_images(service):
    att = await service.ingest("memo.docx", F.docx())
    assert F.NAME in att.text and F.EID in att.text and "Coastal Development Authority" in att.text
    assert att.label == Level.CONFIDENTIAL and "MSIP" in att.label_source
    assert att.images_read == 1 and att.elements["signatures"] == 1
    assert att.level_floor == Level.CONFIDENTIAL  # signature/seal floor
    block = render(att)
    assert block.startswith("[[SH-LABEL:CONFIDENTIAL]]") and "pixels not sent" in block


async def test_label_guid_in_policy_wins(settings, config_dir):
    from .conftest import set_policy

    set_policy(config_dir, msip_labels={F.LABEL_GUID: "SECRET"})
    svc = DocumentService(Policy(settings.policy_path), FakeReader())
    att = await svc.ingest("memo.docx", F.docx(label="Anything"))
    assert att.label == Level.SECRET


async def test_pptx_slides_tables_notes_pictures(service):
    att = await service.ingest("deck.pptx", F.pptx())
    assert "--- Slide 1 ---" in att.text and F.IBAN in att.text and "[Speaker notes]" in att.text
    assert att.pages == 1 and att.unit == "slides" and att.images_read == 1


async def test_xlsx_includes_hidden_sheets_and_label(service):
    att = await service.ingest("book.xlsx", F.xlsx())
    assert "Sheet: Staff (hidden)" in att.text and F.EID in att.text
    assert att.label == Level.SENSITIVE  # "Highly Confidential" -> Sensitive
    assert any("hidden sheet" in w for w in att.warnings)


async def test_pdf_text_and_metadata_label(service):
    att = await service.ingest("memo.pdf", F.pdf_text("Secret"))
    assert att.pages == 2 and F.EID in att.text and att.label == Level.SECRET


async def test_scanned_pdf_pages_are_read_locally(service):
    att = await service.ingest("scan.pdf", F.pdf_scanned())
    assert "[Scanned page, read locally]" in att.text and F.NAME in att.text
    assert service.reader.calls >= 1


async def test_encrypted_pdf_is_refused(service):
    with pytest.raises(AttachmentError) as e:
        await service.ingest("locked.pdf", F.pdf_encrypted())
    assert e.value.code == "SH_DOC_ENCRYPTED"


async def test_page_limit(settings, config_dir):
    from .conftest import set_policy

    set_policy(config_dir, attachments={"max_pages": 1})
    svc = DocumentService(Policy(settings.policy_path), FakeReader())
    with pytest.raises(AttachmentError) as e:
        await svc.ingest("memo.pdf", F.pdf_text())
    assert e.value.code == "SH_DOC_TOO_MANY_PAGES"


async def test_email_with_nested_attachment_and_label(service):
    att = await service.ingest("mail.eml", F.eml())
    assert "Subject: Award memo" in att.text and "Nested file: memo.docx" in att.text
    assert att.parts == ["memo.docx"] and att.label == Level.SENSITIVE


async def test_sqlite_schema_rows_and_blobs(service):
    att = await service.ingest("hr.db", F.sqlite_db())
    assert "[Schema] CREATE TABLE staff" in att.text and F.IBAN in att.text and "<blob" in att.text
    assert "View: names" in att.text


@pytest.mark.parametrize(
    "name, data, expect",
    [
        ("t.parquet", F.parquet(), F.EID),
        ("t.csv", F.CSV, F.EID),
        ("d.json", F.JSON, F.NAME),
        ("b.epub", F.epub(), F.ORG),
        ("x.svg", F.SVG, F.NAME),
    ],
)
async def test_data_and_book_formats(service, name, data, expect):
    assert expect in (await service.ingest(name, data)).text


async def test_html_drops_scripts_keeps_tables_and_alt_text(service):
    att = await service.ingest("p.html", F.HTML)
    assert "steal()" not in att.text and F.EID in att.text and "[image: seal of the authority]" in att.text


async def test_xml_entities_are_never_expanded(service):
    att = await service.ingest("bomb.xml", F.XML_BOMB)
    assert "lollol" not in att.text


async def test_archives_are_unpacked_recursively(service):
    att = await service.ingest("pack.zip", F.zip_of({"m.docx": F.docx(), "setup.exe": F.EXE, "t.csv": F.CSV}))
    assert att.parts == ["m.docx", "t.csv"] and any("setup.exe" in w for w in att.warnings)
    assert att.label == Level.CONFIDENTIAL  # carried up from the nested Word file
    tgz = await service.ingest("pack.tgz", F.tar_gz_of({"m.csv": F.CSV}))
    assert F.EID in tgz.text


def _damage_member(data: bytes, member: str) -> bytes:
    """A ZIP container with the first stored bytes of ``member`` overwritten. The list of members
    at the end is intact, so the file is still recognised; reading the member fails."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info = zf.getinfo(member)
    name_len, extra_len = struct.unpack("<HH", data[info.header_offset + 26 : info.header_offset + 30])
    start = info.header_offset + 30 + name_len + extra_len
    n = min(8, info.compress_size)
    return data[:start] + b"\xff" * n + data[start + n :]


def _docx_without_content_types() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(F.docx())) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            if info.filename != "[Content_Types].xml":
                dst.writestr(info, src.read(info))
    return out.getvalue()


_TGZ = F.tar_gz_of({"m.csv": F.CSV, "notes.txt": b"notes " * 2000})
DAMAGED = {
    "zip-member": ("pack.zip", _damage_member(F.zip_of({"t.csv": F.CSV * 20}), "t.csv"), "archive"),
    "docx-member": ("memo.docx", _damage_member(F.docx(), "[Content_Types].xml"), "Word document"),
    "docx-part-missing": ("memo.docx", _docx_without_content_types(), "Word document"),
    "tar-gz-cut-short": ("pack.tar.gz", _TGZ[: len(_TGZ) // 2], "archive"),
    "tar-gz-bad-checksum": ("pack.tar.gz", _TGZ[:-8] + bytes(8), "archive"),
    "tar-cut-short": ("pack.tar", gzip.decompress(_TGZ)[:700], "archive"),
}


@pytest.fixture(params=["worker", "in-process"])
def either_service(request, settings):
    """The document service with its parsers in the isolated worker, and in this process (SH_DOC_ISOLATION=off)."""
    runtime = None if request.param == "worker" else build_runtime(isolation=False)
    return DocumentService(Policy(settings.policy_path), FakeReader(), runtime=runtime)


@pytest.mark.parametrize("name, data, what", DAMAGED.values(), ids=DAMAGED.keys())
async def test_a_damaged_container_is_an_attachment_error(either_service, name, data, what):
    """zipfile.BadZipFile, zlib.error, KeyError, EOFError, gzip.BadGzipFile and tarfile.ReadError
    left the extractors as they were; the callers handle only AttachmentError (review, 11 Dec)."""
    with pytest.raises(AttachmentError) as e:
        await either_service.ingest(name, data)
    assert (e.value.status, e.value.code) == (422, "SH_DOC_UNREADABLE")
    assert e.value.message == f"{name}: the {what} is damaged and cannot be read"


async def test_a_damaged_file_inside_an_archive_is_skipped_and_the_rest_is_read(either_service):
    damaged = {f"{i}-{name}": data for i, (name, data, _) in enumerate(DAMAGED.values())}
    att = await either_service.ingest("pack.zip", F.zip_of({"t.csv": F.CSV, **damaged}))
    assert att.parts == ["t.csv"] and F.EID in att.text
    assert all(any(name in w for w in att.warnings) for name in damaged)


async def test_a_damaged_upload_is_reported_for_that_file_only(gateway, settings, client):
    """With the parsers in the gateway's own process, the library's error was a 500 for the whole upload."""
    runtime = build_runtime(isolation=False)
    gateway.documents = DocumentService(Policy(settings.policy_path), FakeReader(), runtime=runtime)
    files = [("files", (name, data, "application/octet-stream")) for name, data, _ in DAMAGED.values()]
    files.append(("files", ("t.csv", F.CSV, "application/octet-stream")))
    r = await client.post("/v1/documents", files=files, headers={"Authorization": headers()["Authorization"]})
    *bad, ok = r.json()["documents"]
    assert r.status_code == 200 and [d["error"]["code"] for d in bad] == ["SH_DOC_UNREADABLE"] * len(DAMAGED)
    assert F.EID in ok["text"]


async def test_size_limit(settings, config_dir):
    from .conftest import set_policy

    set_policy(config_dir, attachments={"max_bytes": 1000})
    svc = DocumentService(Policy(settings.policy_path), FakeReader())
    with pytest.raises(AttachmentError) as e:
        await svc.ingest("memo.docx", F.docx())
    assert e.value.code == "SH_DOC_TOO_LARGE"


def test_images_lose_exif_including_gps():
    out = normalise_image(F.jpeg_with_gps())
    with Image.open(io.BytesIO(out)) as im:
        assert not im.getexif() and im.format == "PNG"


async def test_unreadable_image_raises_the_floor(service):
    service.reader.fail = True
    att = await service.ingest("s.png", F.png())
    assert att.level_floor == Level.CONFIDENTIAL and att.warnings


# ---------------------------------------------------------------- through the gateway


def _data_url(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


@pytest.fixture
def gateway_docs(gateway, settings):
    gateway.documents = DocumentService(Policy(settings.policy_path), FakeReader())
    return gateway


async def test_image_in_chat_is_converted_and_masked(gateway_docs, client, fakes):
    _, _, egress = fakes
    msg = {
        "role": "user",
        "content": [
            {"type": "text", "text": "Who signed this letter?"},
            {"type": "image_url", "image_url": {"url": _data_url("image/png", F.png())}},
        ],
    }
    r = await client.post("/v1/chat/completions", json={"messages": [msg]}, headers=headers("img1"))
    assert r.status_code == 200 and r.headers["x-sh-lane"] == "cloud"
    sent = egress.payload_text()
    assert F.NAME not in sent and "official seal" in sent and "image_url" not in sent
    assert r.headers["x-sh-level"] in ("CONFIDENTIAL", "SENSITIVE")  # signature floor


async def test_file_part_in_chat_is_read_and_labelled(gateway_docs, client, fakes):
    _, _, egress = fakes
    part = {"type": "file", "file": {"filename": "memo.pdf", "file_data": _data_url("application/pdf", F.pdf_text())}}
    r = await client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": [{"type": "text", "text": "Summarise."}, part]}]},
        headers=headers("file1"),
    )
    assert r.headers["x-sh-level"] == "SECRET" and r.headers["x-sh-lane"] == "local"  # PDF label: Secret
    assert egress.calls == []


async def test_remote_attachment_urls_are_not_fetched(gateway_docs, client):
    msg = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.com/x.png"}}]}
    r = await client.post("/v1/chat/completions", json={"messages": [msg]}, headers=headers("img2"))
    assert r.status_code == 422 and r.json()["error"]["code"] == "SH_REMOTE_ATTACHMENT"


async def test_documents_endpoint(gateway_docs, client):
    files = [
        ("files", ("memo.docx", F.docx(), "application/octet-stream")),
        ("files", ("setup.exe", F.EXE, "application/octet-stream")),
    ]
    r = await client.post("/v1/documents", files=files, headers={"Authorization": headers()["Authorization"]})
    ok, bad = r.json()["documents"]
    assert ok["label"] == "CONFIDENTIAL" and ok["text"].startswith("[[SH-LABEL:")
    assert bad["error"]["code"] == "SH_DOC_TYPE_REFUSED"


async def test_attached_document_text_is_masked_on_egress(gateway_docs, client, fakes):
    _, _, egress = fakes
    r = await client.post(
        "/v1/documents",
        files=[("files", ("memo.docx", F.docx(), "x"))],
        headers={"Authorization": headers()["Authorization"]},
    )
    text = r.json()["documents"][0]["text"]
    await client.post("/v1/chat/completions", json=chat(text + "\n\nWho approved the award?"), headers=headers("doc1"))
    sent = egress.payload_text()
    assert F.NAME not in sent and F.EID not in sent and F.IBAN not in sent


# ---------------------------------------------------------------- MCP server path checks


def test_mcp_paths_are_confined(tmp_path, monkeypatch):
    from secure_hermes.attachments.mcp_server import allowed_roots, check_path

    monkeypatch.setenv("SH_DOC_ROOTS", str(tmp_path))
    roots = allowed_roots()
    (tmp_path / "ok.txt").write_text("x")
    assert check_path(str(tmp_path / "ok.txt"), roots).name == "ok.txt"
    for bad in ("/etc/passwd", str(tmp_path / ".." / "outside.txt"), str(tmp_path / ".ssh" / "id_rsa")):
        with pytest.raises(AttachmentError):
            check_path(bad, roots)


def test_a_refused_path_does_not_name_the_server_folders(tmp_path, monkeypatch):
    """Found by the files-in/out runner (2026-12-08): the refusal listed the allowed folders as
    absolute paths, so the server's home folder, its account name, went to the model and the answer."""
    from secure_hermes.attachments import mcp_server as M

    outside = tmp_path / "elsewhere" / "shared-drive"
    outside.mkdir(parents=True)
    roots = [(M.REPO_ROOT / "var" / "uploads").resolve(), outside.resolve()]
    with pytest.raises(AttachmentError) as err:
        M.check_path("/etc/passwd", roots)
    message = err.value.message
    assert "var/uploads" in message and "shared-drive" in message
    assert str(M.REPO_ROOT) not in message and str(tmp_path) not in message
    assert os.path.expanduser("~") not in message


async def test_mcp_read_document_tool(tmp_path, monkeypatch, service):
    from secure_hermes.attachments.mcp_server import build_server, in_process_reader

    monkeypatch.setenv("SH_DOC_ROOTS", str(tmp_path))
    (tmp_path / "memo.docx").write_bytes(F.docx())
    server = build_server(in_process_reader(service))
    result = await server.call_tool("read_document", {"path": str(tmp_path / "memo.docx")})
    text = json.dumps(result, default=str)
    assert "SH-LABEL:CONFIDENTIAL" in text and F.EID in text


async def test_mcp_reader_reads_through_the_gateway_with_the_runtime_key(tmp_path, monkeypatch, gateway_docs, client):
    """The reader holds no provider key: it posts the file to /v1/documents (ADR-29)."""
    from secure_hermes.attachments.mcp_server import GatewayReader, build_server

    for var in ("CORE42_API_KEY", "AZURE_FOUNDRY_API_KEY", "SH_ADMIN_KEYS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SH_DOC_ROOTS", str(tmp_path))
    (tmp_path / "memo.docx").write_bytes(F.docx())
    (tmp_path / "setup.exe").write_bytes(F.EXE)
    server = build_server(GatewayReader("http://gw", GATEWAY_KEY, http=client))
    text = json.dumps(await server.call_tool("read_document", {"path": str(tmp_path / "memo.docx")}), default=str)
    assert "SH-LABEL:CONFIDENTIAL" in text and F.EID in text
    refused = json.dumps(await server.call_tool("read_document", {"path": str(tmp_path / "setup.exe")}), default=str)
    assert "SH_DOC_TYPE_REFUSED" in refused
    wrong_key = build_server(GatewayReader("http://gw", "not-a-key", http=client))
    denied = json.dumps(await wrong_key.call_tool("read_document", {"path": str(tmp_path / "memo.docx")}), default=str)
    assert "SH_UNAUTHORIZED" in denied and F.EID not in denied


# ---------------------------------------------------------------- converters (need local tools)


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice not installed")
@pytest.mark.parametrize("target", ["doc", "odt", "rtf"])
async def test_legacy_and_opendocument_via_libreoffice(service, tmp_path, target):
    src = tmp_path / "memo.docx"
    src.write_bytes(F.docx(label=None, with_image=False))
    subprocess.run(
        [
            "soffice",
            f"-env:UserInstallation={(tmp_path / 'p').as_uri()}",
            "--headless",
            "--convert-to",
            target,
            "--outdir",
            str(tmp_path),
            str(src),
        ],
        capture_output=True,
        timeout=120,
        check=True,
    )
    att = await service.ingest(f"memo.{target}", (tmp_path / f"memo.{target}").read_bytes())
    assert F.NAME in att.text and att.kind == target


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("ffmpeg"), reason="needs macOS `say` and ffmpeg")
async def test_audio_and_video_are_transcribed_locally(service, tmp_path):
    pytest.importorskip("faster_whisper")
    aiff = tmp_path / "s.aiff"
    subprocess.run(["say", "-o", str(aiff), "Operation Blue Falcon starts on Monday."], check=True)
    wav = tmp_path / "s.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(aiff), str(wav)], check=True)
    att = await service.ingest("note.wav", wav.read_bytes())
    assert "[Transcript" in att.text and "falcon" in att.text.lower()
    mp4 = tmp_path / "v.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=white:s=320x240:d=3",
            "-i",
            str(wav),
            "-shortest",
            "-pix_fmt",
            "yuv420p",
            str(mp4),
        ],
        check=True,
    )
    vid = await service.ingest("clip.mp4", mp4.read_bytes())
    assert vid.kind == "video" and "falcon" in vid.text.lower() and vid.images_read >= 1
    if service.runtime.parser.isolated:  # transcription ran offline: in the worker (no network at all) ...
        from secure_hermes.attachments.isolation import _scrubbed_env

        assert _scrubbed_env(str(tmp_path))["HF_HUB_OFFLINE"] == "1"
    else:  # ... or in this process
        assert os.environ.get("HF_HUB_OFFLINE") == "1"


async def test_files_over_the_limit_are_refused_not_dropped(gateway_docs, client):
    files = [("files", (f"n{i}.txt", b"note", "text/plain")) for i in range(12)]
    r = await client.post("/v1/documents", files=files, headers={"Authorization": headers()["Authorization"]})
    docs = r.json()["documents"]
    assert len(docs) == 12 and [d["error"]["code"] for d in docs[10:]] == ["SH_DOC_TOO_MANY"] * 2
