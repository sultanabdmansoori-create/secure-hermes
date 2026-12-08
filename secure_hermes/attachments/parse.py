"""The untrusted half of sh-docs: bytes in, a JSON-safe ``Parsed`` tree out, no network, no keys.

Everything that reads the content of an uploaded file lives here: type sniffing, the per-format
extractors, LibreOffice, ffmpeg, Whisper and the image decoding that turns every picture into a
clean PNG. It runs in the isolated worker (``secure_hermes.attachments.worker``) by default, or in
the gateway process when isolation is off. The other half (``service.py``) holds the policy and
the vision-model client: it gets only this tree, never the parsers' objects.

    bytes ─ sniff ─ extract / convert / transcribe ─ images → PNG ─ nested files (recursively)
          → Parsed{kind, blocks, labels, markings, images as PNG, transcript, frames, children}
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass, field

from PIL import Image

from . import extract as ex_mod
from .convert import (
    SOFFICE_TARGET,
    decode_audio,
    image_to_png_with_ffmpeg,
    media_duration,
    soffice_convert,
    video_frames,
)
from .types import AttachmentError, sha256, sniff
from .vision import ImageUnreadable, normalise_image

MAX_DEPTH = 2

_EXTRACTORS = {
    "pdf": ex_mod.extract_pdf,
    "docx": ex_mod.extract_docx,
    "pptx": ex_mod.extract_pptx,
    "xlsx": ex_mod.extract_xlsx,
    "epub": ex_mod.extract_epub,
    "email": ex_mod.extract_email,
    "msg": ex_mod.extract_msg,
    "sqlite": ex_mod.extract_sqlite,
    "parquet": ex_mod.extract_parquet,
    "csv": ex_mod.extract_csv,
    "json": ex_mod.extract_json,
    "html": ex_mod.extract_html,
    "xml": ex_mod.extract_xml,
    "text": ex_mod.extract_text,
}


@dataclass
class ImagePart:
    """One picture to read: where it is, and the clean PNG, or why it could not be decoded."""

    where: str
    png: bytes | None = None
    error: str | None = None


@dataclass
class Parsed:
    """One file, parsed: what the trusted side needs to build an ``Attachment``, and nothing else.

    A nested file that could not be read has ``error`` set (status, code, message) and no content.
    """

    name: str
    kind: str = ""
    sha256: str = ""
    size: int = 0
    pages: int | None = None
    unit: str = ""
    warnings: list[str] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)  # may hold {{SCAN:n}} placeholders
    labels: list[tuple[str, str | None, str]] = field(default_factory=list)  # (guid, name, source)
    markings_text: str = ""
    images: list[ImagePart] = field(default_factory=list)  # pictures and SCAN:n page renders
    transcript: str | None = None  # the speech block of audio and video
    frames: list[ImagePart] = field(default_factory=list)  # video key frames
    children: list[Parsed] = field(default_factory=list)
    error: dict | None = None

    def to_json(self) -> dict:
        """A JSON-safe dict (PNG bytes as base64)."""
        out = {k: v for k, v in self.__dict__.items() if k not in ("images", "frames", "children")}
        out["images"] = [_part_json(p) for p in self.images]
        out["frames"] = [_part_json(p) for p in self.frames]
        out["children"] = [c.to_json() for c in self.children]
        return out

    @classmethod
    def from_json(cls, d: dict) -> Parsed:
        """Rebuild from ``to_json`` output, checking types: the worker's output is not trusted blindly."""
        p = cls(
            name=str(d["name"]),
            kind=str(d.get("kind", "")),
            sha256=str(d.get("sha256", "")),
            size=int(d.get("size", 0)),
            pages=None if d.get("pages") is None else int(d["pages"]),
            unit=str(d.get("unit", "")),
            warnings=[str(w) for w in d.get("warnings", [])],
            blocks=[str(b) for b in d.get("blocks", [])],
            labels=[(str(g), None if n is None else str(n), str(s)) for g, n, s in d.get("labels", [])],
            markings_text=str(d.get("markings_text", "")),
            transcript=None if d.get("transcript") is None else str(d["transcript"]),
            error=None if d.get("error") is None else _error_json(d["error"]),
        )
        p.images = [_part_from(x) for x in d.get("images", [])]
        p.frames = [_part_from(x) for x in d.get("frames", [])]
        p.children = [cls.from_json(c) for c in d.get("children", [])]
        return p


def _part_json(p: ImagePart) -> dict:
    return {"where": p.where, "png": base64.b64encode(p.png).decode() if p.png else None, "error": p.error}


def _part_from(x: dict) -> ImagePart:
    png = base64.b64decode(x["png"], validate=True) if x.get("png") else None
    return ImagePart(str(x["where"]), png, None if x.get("error") is None else str(x["error"]))


def _error_json(e: dict) -> dict:
    return {"status": int(e["status"]), "code": str(e["code"]), "message": str(e["message"])}


def error_of(exc: AttachmentError) -> dict:
    """An AttachmentError as the JSON the worker returns."""
    return {"status": exc.status, "code": exc.code, "message": exc.message}


# ---------------------------------------------------------------- entry point


def parse_tree(name: str, data: bytes, limits: ex_mod.Limits, transcriber, depth: int = 0) -> Parsed:
    """Parse one file and its nested files (archive members, e-mail attachments) up to ``MAX_DEPTH``.

    Raises AttachmentError when the file itself is refused or unreadable; a nested file that fails
    is kept as a child with ``error`` set, so the trusted side can say it was skipped.
    """
    if len(data) > limits.max_bytes:
        raise AttachmentError(
            413,
            "SH_DOC_TOO_LARGE",
            f"{name}: {len(data) / 1e6:.1f} MB is over the {limits.max_bytes / 1e6:.0f} MB limit",
        )
    kind = sniff(name, data)
    p = Parsed(name=name, kind=kind, sha256=sha256(data), size=len(data))
    try:
        ex = _extract(kind, data, limits)
    except AttachmentError as exc:
        exc.message = exc.message if exc.message.startswith(name) else f"{name}: {exc.message}"
        raise
    p.pages, p.unit, p.warnings = ex.pages, ex.unit, list(ex.warnings)
    p.blocks, p.labels, p.markings_text = list(ex.blocks), list(ex.labels), ex.markings_text

    # Images: scanned pages first (they replace their placeholder), then the other pictures.
    scans = [(w, d) for w, d in ex.images if w.startswith("SCAN:")]
    others = [(w, d) for w, d in ex.images if not w.startswith("SCAN:")]
    if kind == "image":
        others = [("the image", data)]
    p.images = prepare_images(scans + others, limits, p.warnings)

    if kind in ("audio", "video"):
        _media(kind, data, limits, transcriber, p)

    for child_name, child_data in ex.children:
        if depth + 1 > MAX_DEPTH:
            p.warnings.append(f"{child_name}: nested too deeply; skipped")
            continue
        try:
            p.children.append(parse_tree(child_name, child_data, limits, transcriber, depth + 1))
        except AttachmentError as exc:
            p.children.append(Parsed(name=child_name, error=error_of(exc)))
    return p


def _extract(kind: str, data: bytes, limits: ex_mod.Limits) -> ex_mod.Extracted:
    if kind in SOFFICE_TARGET:
        converted = soffice_convert(kind, data)
        ex = _EXTRACTORS[SOFFICE_TARGET[kind]](converted, limits)
        ex.warnings.append(f"converted from .{kind} with LibreOffice")
        return ex
    if kind in ("zip", "tar", "gzip"):
        return ex_mod.extract_archive(kind, data, limits)
    if kind in ("image", "audio", "video"):
        return ex_mod.Extracted(pages=None)
    return _EXTRACTORS[kind](data, limits)


def prepare_images(images: list[tuple[str, bytes]], limits: ex_mod.Limits, warnings: list[str]) -> list[ImagePart]:
    """Drop icons, cap the count, and decode each picture into a clean PNG (metadata stripped).

    A format Pillow cannot decode (HEIC, AVIF) is converted with ffmpeg first; a picture that still
    cannot be decoded is returned with its error, and the trusted side treats it as unread.
    """
    picked = [(w, d) for w, d in images if w.startswith("SCAN:") or _big_enough(d, limits.min_image_side)]
    if len(picked) > limits.max_images:
        warnings.append(f"only the first {limits.max_images} images were read")
        picked = picked[: limits.max_images]
    return [_to_png(where, data) for where, data in picked]


def _to_png(where: str, data: bytes) -> ImagePart:
    try:
        return ImagePart(where, normalise_image(data))
    except ImageUnreadable as exc:
        error = str(exc)
    converted = image_to_png_with_ffmpeg(data)
    if converted is not None:
        try:
            return ImagePart(where, normalise_image(converted))
        except ImageUnreadable as exc:
            error = str(exc)
    return ImagePart(where, None, error)


def _media(kind: str, data: bytes, limits: ex_mod.Limits, transcriber, p: Parsed) -> None:
    duration = media_duration(data)
    p.pages, p.unit = (int(duration) if duration else None), "seconds"
    if duration and duration > limits.max_media_seconds:
        p.warnings.append(f"only the first {limits.max_media_seconds // 60} minutes were transcribed")
    samples = decode_audio(data, limits.max_media_seconds)
    if samples is not None and len(samples) > 1600:
        transcript, lang = transcriber.transcribe(samples)
        p.transcript = f"[Transcript, language: {lang}]\n{transcript or '(no speech detected)'}"
    elif kind == "audio":
        raise AttachmentError(422, "SH_DOC_UNREADABLE", "the audio could not be decoded")
    if kind == "video":
        p.frames = prepare_images(video_frames(data, duration), limits, p.warnings)


def _big_enough(data: bytes, min_side: int) -> bool:
    try:
        with Image.open(io.BytesIO(data)) as im:
            return min(im.size) >= min_side
    except Exception:  # noqa: BLE001 - let the decoder decide (and fall back to ffmpeg)
        return True
