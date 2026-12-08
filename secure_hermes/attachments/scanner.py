"""Malware scan of every upload with ClamAV's daemon (sh-docs; architecture §B, §K, FR4).

The bytes go to clamd over its INSTREAM command (``SH_CLAMD_URL``: ``unix:///path/clamd.sock``,
a socket path, or ``tcp://host:3310``) before any parser sees them. The scanner fails closed:

* a detection blocks the file as malware (403, ``SH_DOC_MALWARE``, as I2 lists);
* a configured scanner that cannot be reached, times out or answers with an error (for example a
  file over clamd's ``StreamMaxLength``) blocks the file too (503, ``SH_DOC_SCANNER_UNAVAILABLE``);
* not configured: no scan, and ``/readyz`` shows the scanner as off.

INSTREAM: ``zINSTREAM\\0``, then chunks as a 4-byte big-endian length and the bytes, then a zero
length; clamd answers ``stream: OK``, ``stream: <signature> FOUND`` or ``... ERROR``, ending in NUL.
"""

from __future__ import annotations

import asyncio
import logging
import struct
from urllib.parse import urlsplit

from .types import AttachmentError

log = logging.getLogger(__name__)

CHUNK = 64 * 1024


class ScannerUnavailable(RuntimeError):
    """clamd could not be reached or could not scan the file."""


class MalwareScanner:
    """A clamd client. ``check`` raises AttachmentError for malware or when the scan cannot be done."""

    def __init__(self, url: str, timeout_s: float = 30.0):
        self.url = url
        self.timeout_s = timeout_s
        self._unix, self._host, self._port = _parse_url(url)

    async def check(self, name: str, data: bytes) -> None:
        """Block ``data`` (raise) unless clamd scanned it and found nothing."""
        try:
            signature = await self.scan(data)
        except ScannerUnavailable as exc:
            log.error("malware scanner unavailable (%s): document blocked", exc)
            raise AttachmentError(
                503,
                "SH_DOC_SCANNER_UNAVAILABLE",
                f"{name}: the malware scanner is unavailable, so the file was blocked and not read. Try again later.",
            ) from exc
        if signature is not None:
            log.warning("malware scanner found %s: document blocked", signature)
            raise AttachmentError(
                403,
                "SH_DOC_MALWARE",
                f"{name}: the malware scanner found {signature}; the file was blocked and not read.",
            )

    async def scan(self, data: bytes) -> str | None:
        """The signature clamd found, or None when the file is clean. Raises ScannerUnavailable."""
        try:
            reply = await asyncio.wait_for(self._instream(data), self.timeout_s)
        except TimeoutError as exc:
            raise ScannerUnavailable(f"no answer within {self.timeout_s:.0f} s") from exc
        except OSError as exc:
            raise ScannerUnavailable(f"{type(exc).__name__}: {exc.strerror or exc}") from exc
        return _verdict(reply)

    async def ping(self) -> bool:
        """True when clamd answers PING with PONG (for /readyz)."""
        try:
            return await asyncio.wait_for(self._command(b"zPING\0"), 3.0) == "PONG"
        except (OSError, TimeoutError, ScannerUnavailable):
            return False

    async def _connect(self):
        if self._unix is not None:
            return await asyncio.open_unix_connection(self._unix)
        return await asyncio.open_connection(self._host, self._port)

    async def _instream(self, data: bytes) -> str:
        reader, writer = await self._connect()
        try:
            try:
                writer.write(b"zINSTREAM\0")
                for i in range(0, len(data), CHUNK):
                    chunk = data[i : i + CHUNK]
                    writer.write(struct.pack("!I", len(chunk)) + chunk)
                    await writer.drain()
                writer.write(struct.pack("!I", 0))
                await writer.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                # clamd closes the stream past its StreamMaxLength (25 MB by default)
                raise ScannerUnavailable("clamd stopped reading the file (over its StreamMaxLength?)") from exc
            return await _read_reply(reader)
        finally:
            writer.close()

    async def _command(self, command: bytes) -> str:
        reader, writer = await self._connect()
        try:
            writer.write(command)
            await writer.drain()
            return await _read_reply(reader)
        finally:
            writer.close()


async def _read_reply(reader: asyncio.StreamReader) -> str:
    try:
        raw = await reader.readuntil(b"\0")
    except asyncio.IncompleteReadError as exc:
        raw = exc.partial
    except asyncio.LimitOverrunError as exc:
        raise ScannerUnavailable("clamd's answer was too long") from exc
    reply = raw.rstrip(b"\0").decode("utf-8", "replace").strip()
    if not reply:
        raise ScannerUnavailable("clamd closed the connection without an answer")
    return reply


def _verdict(reply: str) -> str | None:
    """``stream: OK`` -> None; ``stream: Sig FOUND`` -> "Sig"; anything else is a scan error."""
    body = reply.split(":", 1)[1].strip() if reply.startswith("stream:") else reply
    if body == "OK":
        return None
    if body.endswith(" FOUND"):
        return body[: -len(" FOUND")].strip() or "an unnamed signature"
    raise ScannerUnavailable(f"scan error: {reply[:200]}")


def _parse_url(url: str) -> tuple[str | None, str | None, int | None]:
    """(unix socket path, host, port) from ``unix:///path``, ``/path``, ``tcp://host:port`` or ``host:port``."""
    url = url.strip()
    if url.startswith("/"):
        return url, None, None
    parts = urlsplit(url if "://" in url else f"tcp://{url}")
    if parts.scheme == "unix":
        return parts.path, None, None
    if parts.scheme == "tcp" and parts.hostname:
        return None, parts.hostname, parts.port or 3310
    raise ValueError(f"SH_CLAMD_URL must be unix:///path/to/clamd.sock or tcp://host:port, not {url!r}")
