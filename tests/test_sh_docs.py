"""sh-docs hardening: the isolated parse worker, the ClamAV scan and the asynchronous upload (I2).

The worker tests start real worker processes (sandbox-exec on macOS, unshare or rlimits on Linux);
the scanner tests talk to a fake clamd that speaks INSTREAM; the queue tests use the SQLite table.
"""

from __future__ import annotations

import asyncio
import shutil
import socket
import sqlite3
import struct
import tempfile
import threading
import time
from pathlib import Path

import pytest

from secure_hermes.attachments.isolation import MODE_RLIMITS, IsolatedParser, WorkerLimits
from secure_hermes.attachments.jobs import DocumentJobs
from secure_hermes.attachments.runtime import DocsRuntime, build
from secure_hermes.attachments.scanner import MalwareScanner
from secure_hermes.attachments.service import DocumentService
from secure_hermes.attachments.types import AttachmentError
from secure_hermes.policy import Policy

from . import fixtures_files as F
from .conftest import GATEWAY_KEY, OTHER_KEY
from .test_attachments import FakeReader

# The EICAR test file, built from two halves so the source file itself is not flagged.
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


def _auth(key: str = GATEWAY_KEY) -> dict:
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def worker_parser():
    parser = IsolatedParser(WorkerLimits(timeout_s=60), spares=0)
    yield parser
    parser.close()


def _service(settings, parser=None, scanner=None) -> DocumentService:
    runtime = DocsRuntime(parser or build(isolation=False).parser, scanner)
    return DocumentService(Policy(settings.policy_path), FakeReader(), runtime=runtime)


# ---------------------------------------------------------------- the isolated worker


def test_the_worker_has_no_network_no_keys_and_no_writes_outside_its_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("SH_GATEWAY_KEYS", "a-gateway-key")
    monkeypatch.setenv("CORE42_API_KEY", "a-provider-key")
    secret_dir = tmp_path / "secret"
    secret_dir.mkdir()
    (secret_dir / ".env").write_text("CORE42_API_KEY=a-provider-key\n")
    parser = IsolatedParser(WorkerLimits(timeout_s=60), spares=0, deny_read=(str(secret_dir),))
    try:
        outside = tmp_path / "outside.txt"
        checks = parser.selfcheck(write=str(outside), read=str(secret_dir / ".env"))
    finally:
        parser.close()
    assert not any(k.startswith("SH_") or "KEY" in k or "TOKEN" in k for k in checks["env"]), checks["env"]
    assert {"PATH", "HOME", "TMPDIR"} <= set(checks["env"])
    if parser.mode == MODE_RLIMITS:
        pytest.skip("no sandbox on this machine (unprivileged user namespaces off): resource limits only")
    # The same listener this process can reach is refused to the worker.
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        socket.create_connection(srv.getsockname(), timeout=3).close()
    assert checks["connect"].startswith("refused"), checks
    if parser.mode == "sandbox-exec":
        assert checks["write"].startswith("denied") and not outside.exists()
        assert checks["read"].startswith("denied")


async def test_a_crashing_parser_blocks_the_file(settings):
    parser = IsolatedParser(WorkerLimits(timeout_s=60), spares=0, chaos={"kind": "crash"})
    try:
        with pytest.raises(AttachmentError) as e:
            await _service(settings, parser).ingest("memo.docx", F.docx())
    finally:
        parser.close()
    assert e.value.status == 422 and e.value.code == "SH_DOC_PARSER_FAILED"
    assert (
        "crashed (SIG" in e.value.message or "exited with status" in e.value.message
    ) and "blocked" in e.value.message
    assert e.value.message.startswith("memo.docx:")


async def test_a_hanging_parser_times_out_and_blocks_the_file(settings):
    parser = IsolatedParser(WorkerLimits(timeout_s=3), spares=0, chaos={"kind": "hang"})
    t0 = time.monotonic()
    try:
        with pytest.raises(AttachmentError) as e:
            await _service(settings, parser).ingest("memo.docx", F.docx())
    finally:
        parser.close()
    assert e.value.code == "SH_DOC_PARSE_TIMEOUT" and "timed out" in e.value.message
    assert time.monotonic() - t0 < 30


async def test_a_parser_that_writes_outside_its_folder_is_refused_and_the_file_blocked(settings, tmp_path):
    target = tmp_path / "planted.txt"
    parser = IsolatedParser(WorkerLimits(timeout_s=60), spares=0, chaos={"kind": "escape", "path": str(target)})
    if parser.mode != "sandbox-exec":
        parser.close()
        pytest.skip("write confinement is the macOS sandbox profile")
    try:
        with pytest.raises(AttachmentError) as e:
            await _service(settings, parser).ingest("memo.docx", F.docx())
    finally:
        parser.close()
    assert e.value.code == "SH_DOC_UNREADABLE" and "PermissionError" in e.value.message
    assert not target.exists()


async def test_a_worker_parses_like_the_gateway_did(settings, worker_parser):
    svc = _service(settings, worker_parser)
    # One archive for both: built twice, a second tick between them changes its timestamps and size.
    pack = F.zip_of({"m.docx": F.docx(), "setup.exe": F.EXE, "t.csv": F.CSV})
    isolated = await svc.ingest("pack.zip", pack)
    in_process = await _service(settings).ingest("pack.zip", pack)
    assert isolated.text == in_process.text and isolated.summary() == in_process.summary()
    assert isolated.parts == ["m.docx", "t.csv"] and svc.reader.calls >= 1  # pictures still read here


async def test_a_refusal_inside_the_worker_keeps_its_code_and_message(settings, worker_parser):
    with pytest.raises(AttachmentError) as e:
        await _service(settings, worker_parser).ingest("locked.pdf", F.pdf_encrypted())
    assert e.value.code == "SH_DOC_ENCRYPTED" and e.value.message.startswith("locked.pdf:")


def test_ocr_runs_in_the_worker_and_fails_closed(worker_parser):
    assert worker_parser.ocr(b"not a png", "eng") == ""  # unreadable: no text, so the image counts as unread


# ---------------------------------------------------------------- ClamAV (fake clamd speaking INSTREAM)


class FakeClamd:
    """Speaks clamd's zINSTREAM and zPING. ``mode``: "scan", "error" (answers ERROR), "silent" (closes)."""

    def __init__(self):
        self.mode = "scan"
        self.streams: list[bytes] = []
        self.server: asyncio.AbstractServer | None = None

    async def start(self, path: str) -> None:
        self.server = await asyncio.start_unix_server(self._handle, path)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        command = await reader.readuntil(b"\0")
        if command == b"zPING\0":
            writer.write(b"PONG\0")
        elif command == b"zINSTREAM\0":
            data = b""
            while True:
                (size,) = struct.unpack("!I", await reader.readexactly(4))
                if size == 0:
                    break
                data += await reader.readexactly(size)
            self.streams.append(data)
            if self.mode == "error":
                writer.write(b"INSTREAM size limit exceeded. ERROR\0")
            elif self.mode == "scan":
                found = b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" in data
                writer.write(b"stream: Eicar-Test-Signature FOUND\0" if found else b"stream: OK\0")
        await writer.drain()
        writer.close()


@pytest.fixture
async def clamd():
    sock_dir = Path(tempfile.mkdtemp(prefix="shc-", dir="/tmp"))  # unix socket paths: about 100 bytes at most
    fake = FakeClamd()
    await fake.start(str(sock_dir / "clamd.sock"))
    fake.url = f"unix://{sock_dir / 'clamd.sock'}"
    yield fake
    fake.server.close()
    await asyncio.to_thread(shutil.rmtree, sock_dir, True)


async def test_clean_files_pass_the_scan_and_every_byte_is_streamed(settings, clamd):
    data = b"plain meeting notes\n" * 20_000  # several INSTREAM chunks
    svc = _service(settings, scanner=MalwareScanner(clamd.url))
    assert (await svc.ingest("notes.txt", data)).kind == "text"
    assert clamd.streams == [data]
    att = await svc.ingest("memo.docx", F.docx())
    assert att.kind == "docx" and len(clamd.streams) == 2


async def test_eicar_is_blocked_as_malware_before_any_parser_runs(settings, clamd):
    parser = IsolatedParser(WorkerLimits(timeout_s=60), spares=0, chaos={"kind": "crash"})
    try:
        with pytest.raises(AttachmentError) as e:
            await _service(settings, parser, MalwareScanner(clamd.url)).ingest("eicar.txt", EICAR)
    finally:
        parser.close()
    assert e.value.status == 403 and e.value.code == "SH_DOC_MALWARE"  # not the crash: never parsed
    assert "Eicar-Test-Signature" in e.value.message


async def test_an_unreachable_or_failing_scanner_blocks_the_file(settings, clamd, tmp_path):
    down = _service(settings, scanner=MalwareScanner(f"unix://{tmp_path}/nobody.sock"))
    with pytest.raises(AttachmentError) as e:
        await down.ingest("memo.docx", F.docx())
    assert e.value.status == 503 and e.value.code == "SH_DOC_SCANNER_UNAVAILABLE"
    assert "the malware scanner is unavailable" in e.value.message
    clamd.mode = "error"
    with pytest.raises(AttachmentError) as e:
        await _service(settings, scanner=MalwareScanner(clamd.url)).ingest("memo.docx", F.docx())
    assert e.value.code == "SH_DOC_SCANNER_UNAVAILABLE"
    clamd.mode = "silent"
    with pytest.raises(AttachmentError) as e:
        await _service(settings, scanner=MalwareScanner(clamd.url, timeout_s=2)).ingest("memo.docx", F.docx())
    assert e.value.code == "SH_DOC_SCANNER_UNAVAILABLE"


def test_scanner_urls():
    from secure_hermes.attachments.scanner import _parse_url

    assert _parse_url("unix:///var/run/clamd.sock") == ("/var/run/clamd.sock", None, None)
    assert _parse_url("/tmp/c.sock") == ("/tmp/c.sock", None, None)
    assert _parse_url("tcp://127.0.0.1:3310") == (None, "127.0.0.1", 3310)
    assert _parse_url("clamav:3310") == (None, "clamav", 3310)
    with pytest.raises(ValueError):
        _parse_url("http://x")


async def test_readyz_shows_isolation_and_scanner_state(gateway, client, settings, clamd):
    gateway.documents = _service(settings)
    docs = (await client.get("/readyz")).json()["checks"]["documents"]
    assert docs == {"isolation": {"mode": "off"}, "malware_scanner": "off"}
    gateway.documents = _service(settings, scanner=MalwareScanner(clamd.url))
    assert (await client.get("/readyz")).json()["checks"]["documents"]["malware_scanner"] == "ok"
    gateway.documents = _service(settings, scanner=MalwareScanner("unix:///nonexistent/clamd.sock"))
    ready = await client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["checks"]["documents"]["malware_scanner"] == "unavailable"


async def test_the_synchronous_endpoint_reports_malware_per_file(gateway, client, settings, clamd):
    gateway.documents = _service(settings, scanner=MalwareScanner(clamd.url))
    files = [("files", ("memo.docx", F.docx(), "x")), ("files", ("eicar.com", EICAR, "x"))]
    ok, bad = (await client.post("/v1/documents", files=files, headers=_auth())).json()["documents"]
    assert ok["kind"] == "docx" and bad["error"]["code"] == "SH_DOC_MALWARE"


# ---------------------------------------------------------------- asynchronous upload (I2)


async def _wait_done(client, doc_id: str, headers: dict, timeout_s: float = 60):
    deadline = time.monotonic() + timeout_s
    while True:
        r = await client.get(f"/v1/documents/{doc_id}", headers=headers)
        if r.status_code != 200 or r.json()["status"] == "ready" or time.monotonic() > deadline:
            return r
        await asyncio.sleep(0.05)


async def test_async_upload_returns_202_then_the_document(gateway, client, settings):
    gateway.documents = _service(settings)
    r = await client.post(
        "/v1/documents?mode=async",
        files={"file": ("memo.docx", F.docx(), "application/octet-stream")},
        headers={**_auth(), "X-SH-Session": "chat-1"},
    )
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "queued" and body["doc_id"].startswith("doc_") and body["job_id"].startswith("job_")
    assert r.headers["location"] == f"/v1/documents/{body['doc_id']}"
    done = await _wait_done(client, body["doc_id"], _auth())
    assert done.status_code == 200 and done.json()["status"] == "ready"
    doc = done.json()["document"]
    assert doc["label"] == "CONFIDENTIAL" and doc["text"].startswith("[[SH-LABEL:") and F.NAME in doc["text"]
    # Another caller cannot see it; an unknown id is a 404 too.
    assert (await client.get(f"/v1/documents/{body['doc_id']}", headers=_auth(OTHER_KEY))).status_code == 404
    assert (await client.get("/v1/documents/doc_" + "0" * 24, headers=_auth())).status_code == 404
    assert (await client.get(f"/v1/documents/{body['doc_id']}")).status_code == 401


async def test_the_same_file_in_the_same_session_is_a_409_duplicate(gateway, client, settings):
    gateway.documents = _service(settings)
    post = client.post
    send = {"files": {"file": ("memo.docx", F.docx(), "x")}, "headers": {**_auth(), "Prefer": "respond-async"}}
    first = await post("/v1/documents", data={"session_id": "s-a"}, **send)
    again = await post("/v1/documents", data={"session_id": "s-a"}, **send)
    other_session = await post("/v1/documents", data={"session_id": "s-b"}, **send)
    assert first.status_code == 202 and other_session.status_code == 202
    assert again.status_code == 409 and again.json()["error"]["code"] == "SH_DOC_DUPLICATE"
    assert again.json()["doc_id"] == first.json()["doc_id"] and other_session.json()["doc_id"] != first.json()["doc_id"]
    two = [("file", ("a.txt", b"a", "x")), ("file", ("b.txt", b"b", "x"))]
    assert (await post("/v1/documents?mode=async", files=two, headers=_auth())).status_code == 400


async def test_blocked_files_report_their_own_status(gateway, client, settings, clamd):
    gateway.documents = _service(settings, scanner=MalwareScanner(clamd.url))
    sent = {}
    for name, data in (("setup.exe", F.EXE), ("eicar.com", EICAR), ("memo.docx", F.docx())):
        r = await client.post("/v1/documents?mode=async", files={"file": (name, data, "x")}, headers=_auth())
        sent[name] = r.json()["doc_id"]
    exe = await _wait_done(client, sent["setup.exe"], _auth())
    assert exe.status_code == 415 and exe.json()["status"] == "blocked"
    assert exe.json()["error"]["code"] == "SH_DOC_TYPE_REFUSED"
    malware = await _wait_done(client, sent["eicar.com"], _auth())
    assert malware.status_code == 403 and malware.json()["error"]["code"] == "SH_DOC_MALWARE"
    clamd.mode = "silent"  # the scanner goes down: blocked with 503; the same file can be sent again
    gateway.documents = _service(settings, scanner=MalwareScanner(clamd.url, timeout_s=1))
    r = await client.post("/v1/documents?mode=async", files={"file": ("n.txt", b"note", "x")}, headers=_auth())
    down = await _wait_done(client, r.json()["doc_id"], _auth())
    assert down.status_code == 503 and down.json()["error"]["code"] == "SH_DOC_SCANNER_UNAVAILABLE"
    clamd.mode = "scan"
    retry = await client.post("/v1/documents?mode=async", files={"file": ("n.txt", b"note", "x")}, headers=_auth())
    assert retry.status_code == 202 and retry.json()["doc_id"] == r.json()["doc_id"]
    assert (await _wait_done(client, retry.json()["doc_id"], _auth())).json()["status"] == "ready"


async def test_status_moves_queued_running_ready_and_content_is_sealed_at_rest(tmp_path, settings):
    svc = _service(settings)
    jobs = DocumentJobs(tmp_path / "documents.db", lambda: svc)
    view, created = jobs.submit("kOwner", "s1", "award-memo.docx", F.docx())
    assert created and jobs.get("kOwner", view["doc_id"])["status"] == "queued"
    claimed = jobs.claim("w1")
    assert claimed.name == "award-memo.docx" and jobs.get("kOwner", view["doc_id"])["status"] == "running"
    assert jobs.claim("w2") is None  # nothing else queued
    await jobs.process(claimed)
    done = jobs.get("kOwner", view["doc_id"])
    assert done["status"] == "ready" and F.NAME in done["document"]["text"]
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("documents.db*"))
    assert F.NAME.encode() not in raw and b"award-memo" not in raw  # name, upload and text are sealed
    with sqlite3.connect(tmp_path / "documents.db") as db:
        assert db.execute("SELECT data FROM doc_job").fetchone() == (None,)  # the upload is dropped
    # After a restart the key is gone: the row is expired, its content dropped.
    restarted = DocumentJobs(tmp_path / "documents.db", lambda: svc)
    assert restarted.get("kOwner", view["doc_id"])["status"] == "expired"


def test_each_job_is_claimed_once_under_concurrency(tmp_path, settings):
    jobs = DocumentJobs(tmp_path / "documents.db", lambda: None)
    queued = {jobs.submit("kOwner", "s", f"n{i}.txt", f"note {i}".encode())[0]["doc_id"] for i in range(60)}
    claimed: list[str] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        while (job := jobs.claim(f"w{i}")) is not None:
            with lock:
                claimed.append(job.doc_id)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert sorted(claimed) == sorted(queued)  # every job claimed, none twice
    with sqlite3.connect(tmp_path / "documents.db") as db:
        assert db.execute("SELECT COUNT(*) FROM doc_job WHERE status = 'running'").fetchone() == (60,)


def test_rows_older_than_a_day_are_purged(tmp_path):
    jobs = DocumentJobs(tmp_path / "documents.db", lambda: None)
    doc_id = jobs.submit("kOwner", "s", "n.txt", b"note")[0]["doc_id"]
    with sqlite3.connect(tmp_path / "documents.db") as db:
        db.execute("UPDATE doc_job SET created = created - 90000 WHERE doc_id = ?", (doc_id,))
    assert jobs.purge() == 1 and jobs.get("kOwner", doc_id) is None
