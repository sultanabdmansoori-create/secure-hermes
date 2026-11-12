"""Attachment model, errors, and file-type detection by content (magic numbers, not names)."""

from __future__ import annotations

import gzip
import hashlib
import io
import tarfile
import zipfile
from dataclasses import dataclass, field

from ..levels import Level


class AttachmentError(Exception):
    """An attachment that cannot be accepted. The message is shown to the user as is."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


KIND_LABELS = {
    "pdf": "PDF",
    "docx": "Word document",
    "pptx": "PowerPoint deck",
    "xlsx": "Excel workbook",
    "doc": "Word 97-2003 document",
    "xls": "Excel 97-2003 workbook",
    "ppt": "PowerPoint 97-2003 deck",
    "odt": "OpenDocument text",
    "ods": "OpenDocument spreadsheet",
    "odp": "OpenDocument presentation",
    "rtf": "Rich Text document",
    "epub": "EPUB book",
    "msg": "Outlook message",
    "email": "E-mail message",
    "sqlite": "SQLite database",
    "parquet": "Parquet table",
    "csv": "CSV table",
    "json": "JSON",
    "html": "Web page",
    "xml": "XML",
    "text": "Text",
    "image": "Image",
    "audio": "Audio recording",
    "video": "Video",
    "zip": "ZIP archive",
    "tar": "TAR archive",
    "gzip": "Gzip file",
}


@dataclass
class Attachment:
    """An ingested attachment: kind, extracted text, sensitivity label, visual-element floor and warnings.

    ``text`` is plaintext and stays inside the trust boundary; ``summary()`` is the metadata-only view.
    """

    name: str
    kind: str
    sha256: str
    size: int
    text: str = ""  # extracted text in reading order (plaintext: stays inside the trust boundary)
    pages: int | None = None  # pages, slides, sheets, tables, messages or seconds, per kind
    unit: str = ""
    label: Level | None = None  # from metadata or markings
    label_source: str | None = None
    level_floor: Level = Level.OPEN  # from visual elements (faces, signatures, ID documents, ...)
    elements: dict[str, int] = field(default_factory=dict)  # visual element -> images showing it
    images_read: int = 0
    parts: list[str] = field(default_factory=list)  # members of archives / e-mail attachments
    warnings: list[str] = field(default_factory=list)

    @property
    def effective_level(self) -> Level | None:
        """Label or visual floor, if any. An unlabelled file has no level here: the gateway's
        classifier and rules decide, so "unlabelled" is never shown as "Open"."""
        levels = [lv for lv in (self.label,) if lv is not None]
        if self.level_floor > Level.OPEN:
            levels.append(self.level_floor)
        return max(levels) if levels else None

    def summary(self) -> dict:
        """Metadata only (no text), for the portal's attachment chip and logs."""
        eff = self.effective_level
        return {
            "name": self.name,
            "kind": self.kind,
            "kind_label": KIND_LABELS.get(self.kind, self.kind),
            "size": self.size,
            "pages": self.pages,
            "unit": self.unit,
            "label": self.label.name if self.label is not None else None,
            "label_source": self.label_source,
            "level": eff.name if eff is not None else None,
            "elements": self.elements,
            "images_read": self.images_read,
            "parts": self.parts,
            "chars": len(self.text),
            "warnings": self.warnings,
        }


def sha256(data: bytes) -> str:
    """Hex SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


_TEXT_EXT = {
    ".csv": "csv",
    ".tsv": "csv",
    ".json": "json",
    ".jsonl": "json",
    ".ndjson": "json",
    ".geojson": "json",
    ".html": "html",
    ".htm": "html",
    ".xhtml": "html",
    ".xml": "xml",
    ".svg": "xml",
    ".kml": "xml",
    ".eml": "email",
    ".mht": "email",
    ".mhtml": "email",
}
_AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wma", ".aiff", ".aif", ".amr"}
_VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".wmv", ".3gp", ".mpeg", ".mpg"}


_MAGIC = ((b"%PDF", "pdf"), (b"SQLite format 3\x00", "sqlite"), (b"PAR1", "parquet"), (b"{\\rtf", "rtf"))


def sniff(name: str, data: bytes) -> str:
    """Return the attachment kind, or raise AttachmentError for what is refused.

    The content decides, not the name: magic numbers first (refusing programs and RAR/7z), then
    text formats; the extension only separates text formats that look alike.
    """
    if not data:
        raise AttachmentError(422, "SH_DOC_EMPTY", f"{name}: the file is empty.")
    lower = name.lower()
    ext = lower[lower.rfind(".") :] if "." in lower else ""
    kind = _binary_kind(name, data[:32], data, ext)
    if kind is not None:
        return kind
    if _decodes(data):
        return _text_kind(data, ext)
    raise AttachmentError(415, "SH_DOC_TYPE_UNKNOWN", f"{name}: this file type is not recognised.")


def _binary_kind(name: str, head: bytes, data: bytes, ext: str) -> str | None:
    """The kind of a binary file from its magic number; None when it has none we know."""
    for magic, kind in _MAGIC:
        if head.startswith(magic):
            return kind
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return _zip_kind(name, data)
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return _ole_kind(name, data)
    if _is_image(head, data):
        return "image"
    if _is_media(head, data, ext):
        return _media_kind(head, data, ext)
    if len(data) > 262 and data[257:262] == b"ustar":
        return "tar"
    if head.startswith(b"\x1f\x8b"):
        return "gzip"
    if (
        head[:2] == b"MZ"
        or head[:4] == b"\x7fELF"
        or head[:4] in (b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe")
    ):
        raise AttachmentError(415, "SH_DOC_TYPE_REFUSED", f"{name}: executable programs are refused.")
    if head.startswith((b"Rar!", b"7z\xbc\xaf\x27\x1c")):
        raise AttachmentError(
            415,
            "SH_DOC_TYPE_REFUSED",
            f"{name}: RAR and 7z archives are not supported. Use ZIP or attach the files themselves.",
        )
    return None


def _is_image(head: bytes, data: bytes) -> bool:
    return (
        head[:4] in (b"\x89PNG", b"GIF8")
        or head[:3] == b"\xff\xd8\xff"
        or head[:4] in (b"II*\x00", b"MM\x00*")
        or (head[:4] == b"RIFF" and data[8:12] == b"WEBP")
        or head[:2] == b"BM"
        or (data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"mif1", b"avif", b"hevc"))
    )


def _text_kind(data: bytes, ext: str) -> str:
    """The kind of a file that decodes as text: by extension, then by how it starts."""
    if ext in _TEXT_EXT:
        return _TEXT_EXT[ext]
    start = data.lstrip()[:200].lower()
    if start.startswith((b"<!doctype html", b"<html")):
        return "html"
    if start.startswith(b"<?xml") or start.startswith(b"<svg"):
        return "xml"
    if start[:1] in (b"{", b"[") and ext not in (".txt", ".md"):
        return "json"
    if b"\nsubject:" in data[:8000].lower() and (b"\nfrom:" in data[:8000].lower() or data[:5].lower() == b"from:"):
        return "email"
    return "text"


def _decodes(data: bytes) -> bool:
    sample = data[:65536]
    if sample.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf")):
        return True
    for cut in (0, 1, 2, 3):
        try:
            (sample[:-cut] if cut else sample).decode("utf-8")
            return b"\x00" not in sample
        except UnicodeDecodeError:
            continue
    return False


def _is_media(head: bytes, data: bytes, ext: str) -> bool:
    return (
        head.startswith((b"ID3", b"OggS", b"fLaC", b"\x1aE\xdf\xa3", b"#!AMR", b"FORM"))
        or (head[:4] == b"RIFF" and data[8:12] in (b"WAVE", b"AVI "))
        or data[4:8] == b"ftyp"
        or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0 and ext in _AUDIO_EXT)
        or head.startswith(b"\x30\x26\xb2\x75")
        or ext in _AUDIO_EXT | _VIDEO_EXT
    )


def _media_kind(head: bytes, data: bytes, ext: str) -> str:
    if (
        ext in _AUDIO_EXT
        or head.startswith((b"ID3", b"fLaC", b"#!AMR", b"FORM"))
        or (head[:4] == b"RIFF" and data[8:12] == b"WAVE")
        or data[8:11] in (b"M4A", b"M4B")
    ):
        return "audio"
    if ext in (".ogg", ".oga", ".opus"):
        return "audio"
    return "video"


def _zip_kind(name: str, data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
            mimetype = zf.read("mimetype")[:80].decode("ascii", "replace") if "mimetype" in names else ""
    except (zipfile.BadZipFile, KeyError, RuntimeError) as exc:
        raise AttachmentError(422, "SH_DOC_UNREADABLE", f"{name}: the file is damaged and cannot be read.") from exc
    if "word/document.xml" in names:
        return "docx"
    if "ppt/presentation.xml" in names:
        return "pptx"
    if "xl/workbook.xml" in names:
        return "xlsx"
    if mimetype.startswith("application/vnd.oasis.opendocument.text"):
        return "odt"
    if mimetype.startswith("application/vnd.oasis.opendocument.spreadsheet"):
        return "ods"
    if mimetype.startswith("application/vnd.oasis.opendocument.presentation"):
        return "odp"
    if mimetype.startswith("application/epub+zip"):
        return "epub"
    return "zip"


def _ole_kind(name: str, data: bytes) -> str:
    import olefile

    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except OSError as exc:
        raise AttachmentError(422, "SH_DOC_UNREADABLE", f"{name}: the file is damaged and cannot be read.") from exc
    with ole:
        streams = {"/".join(s) for s in ole.listdir()}
    if "EncryptedPackage" in streams or "EncryptionInfo" in streams:
        raise AttachmentError(
            422, "SH_DOC_ENCRYPTED", f"{name}: the file is password-protected. Remove the password and attach it again."
        )
    if any(s.startswith("__substg1.0_") for s in streams):
        return "msg"
    if "WordDocument" in streams:
        return "doc"
    if "Workbook" in streams or "Book" in streams:
        return "xls"
    if "PowerPoint Document" in streams:
        return "ppt"
    raise AttachmentError(415, "SH_DOC_TYPE_UNKNOWN", f"{name}: this legacy Office file type is not recognised.")


def gunzip_limited(data: bytes, limit: int) -> bytes:
    """Decompress gzip data, refusing anything that inflates past ``limit`` bytes (gzip bomb)."""
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
        out = gz.read(limit + 1)
    if len(out) > limit:
        raise AttachmentError(413, "SH_DOC_TOO_LARGE", "the compressed file expands beyond the size limit")
    return out


def is_tar(data: bytes) -> bool:
    """True if ``data`` opens as a TAR archive (used on the contents of a gzip file)."""
    try:
        with tarfile.open(fileobj=io.BytesIO(data)):
            return True
    except tarfile.TarError:
        return False
