"""DocumentService: any attachment in, labelled plain text out (inside the trust boundary).

    bytes ─ sniff ─┬─ convert (LibreOffice: .doc .xls .ppt .odt .ods .odp .rtf)
                   ├─ extract (PDF, Office, e-mail, web, data, database, text)
                   ├─ read images (scans, embedded pictures, photos, video frames) with the local VLM
                   ├─ transcribe speech (audio, video) with local Whisper
                   └─ unpack nested files (ZIP/TAR members, e-mail attachments), recursively
    → labels from metadata and markings, visual-element floors → rendered text block

The rendered block starts with ``[[SH-LABEL:LEVEL]]`` when the document carries a label or a
visual floor, so the gateway's deterministic label rule raises the turn's level. Nothing here
calls the cloud; the text is masked by the normal pipeline before anything leaves.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from collections import OrderedDict

from PIL import Image

from ..levels import Level
from ..policy import Policy
from . import extract as ex_mod
from .convert import (
    SOFFICE_TARGET,
    Transcriber,
    decode_audio,
    image_to_png_with_ffmpeg,
    media_duration,
    soffice_convert,
    video_frames,
)
from .labels import level_for_label
from .types import KIND_LABELS, Attachment, AttachmentError, sha256, sniff
from .vision import ELEMENTS, ImageReader, ImageText, ImageUnreadable

log = logging.getLogger(__name__)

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
_ELEMENT_WORDS = {
    "faces": "faces",
    "signatures": "signatures",
    "stamps_or_seals": "stamps or seals",
    "logos_or_emblems": "logos or emblems",
    "identity_documents": "identity documents",
    "licence_plates": "licence plates",
    "handwriting": "handwriting",
}
MAX_DEPTH = 2


class DocumentService:
    """Turns any attachment into labelled plain text, locally: sniff, extract, read images, transcribe, unpack.

    Limits come from the current policy on every call; ``ingest_cached`` keeps recent results by content.
    """

    def __init__(
        self, policy: Policy, reader: ImageReader, transcriber: Transcriber | None = None, cache_size: int = 128
    ):
        self.policy = policy
        self.reader = reader
        self.transcriber = transcriber or Transcriber()
        self._cache: OrderedDict[str, Attachment] = OrderedDict()
        self._cache_size = cache_size

    async def ingest_cached(self, name: str, data: bytes) -> Attachment:
        """``ingest`` with an in-memory cache by content, so history resent every turn is read once."""
        key = f"{sha256(data)}:{name}"
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        att = await self.ingest(name, data)
        self._cache[key] = att
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return att

    def limits(self) -> ex_mod.Limits:
        """Current extraction limits: the policy's ``attachments`` settings over the ``Limits`` defaults."""
        cfg = self.policy.current().attachments
        return ex_mod.Limits(**{k: v for k, v in cfg.items() if k in ex_mod.Limits.__dataclass_fields__})

    # ---------------------------------------------------------------- entry point

    async def ingest(self, name: str, data: bytes, depth: int = 0) -> Attachment:
        """Read one file into an Attachment: text in reading order, label, visual floor and warnings.

        Archive members and e-mail attachments are ingested recursively up to ``MAX_DEPTH`` and their
        labels and floors carry up to this file; one that fails is skipped with a warning. An image
        that cannot be read raises the floor to Confidential. Raises AttachmentError when the file
        itself is too large, of a refused type or unreadable.
        """
        limits = self.limits()
        if len(data) > limits.max_bytes:
            raise AttachmentError(
                413,
                "SH_DOC_TOO_LARGE",
                f"{name}: {len(data) / 1e6:.1f} MB is over the {limits.max_bytes / 1e6:.0f} MB limit",
            )
        t0 = time.perf_counter()
        kind = sniff(name, data)
        att = Attachment(name=name, kind=kind, sha256=sha256(data), size=len(data))
        try:
            ex = await self._extract(kind, data, limits)
        except AttachmentError as exc:
            exc.message = exc.message if exc.message.startswith(name) else f"{name}: {exc.message}"
            raise
        att.pages, att.unit, att.warnings = ex.pages, ex.unit, list(ex.warnings)
        blocks = list(ex.blocks)

        # Images: scanned pages replace their placeholder; other images follow the text.
        scans = {w: d for w, d in ex.images if w.startswith("SCAN:")}
        others = [(w, d) for w, d in ex.images if not w.startswith("SCAN:")]
        if kind == "image":
            others = [("the image", data)]
        results = await self._read_images(list(scans.items()) + others, limits, att)
        for where, result in results:
            if where.startswith("SCAN:"):
                page = where.split(":", 1)[1]
                blocks = [b.replace(f"{{{{SCAN:{page}}}}}", _scan_text(result)) for b in blocks]
            elif result is not None:
                blocks.append(_image_block(where, result))
        blocks = [re.sub(r"\{\{SCAN:\d+\}\}", "[scanned page: not read]", b) for b in blocks]

        # Speech in audio and video.
        if kind in ("audio", "video"):
            blocks += await self._media(kind, data, limits, att)

        # Nested files: archive members and e-mail attachments.
        for child_name, child_data in ex.children:
            if depth + 1 > MAX_DEPTH:
                att.warnings.append(f"{child_name}: nested too deeply; skipped")
                continue
            try:
                child = await self.ingest(child_name, child_data, depth + 1)
            except AttachmentError as exc:
                att.warnings.append(f"skipped {exc.message}")
                continue
            att.parts.append(child_name)
            blocks.append(render(child, nested=True))
            for k, v in child.elements.items():
                att.elements[k] = att.elements.get(k, 0) + v
            att.images_read += child.images_read
            att.warnings += [f"{child_name}: {w}" for w in child.warnings]
            if child.label is not None and (att.label is None or child.label > att.label):
                att.label, att.label_source = child.label, f"{child.label_source} in {child_name}"
            att.level_floor = max(att.level_floor, child.level_floor)

        self._apply_labels(att, ex)
        text = "\n\n".join(b for b in blocks if b and b.strip())
        if len(text) > limits.max_text_chars:
            att.warnings.append(f"text truncated to the first {limits.max_text_chars:,} characters")
            text = text[: limits.max_text_chars]
        att.text = text
        log.info(
            "ingested %s (%s, %d chars, %d images) in %.0f ms",
            kind,
            att.sha256[:12],
            len(text),
            att.images_read,
            (time.perf_counter() - t0) * 1000,
        )
        return att

    # ---------------------------------------------------------------- steps

    async def _extract(self, kind: str, data: bytes, limits: ex_mod.Limits) -> ex_mod.Extracted:
        if kind in SOFFICE_TARGET:
            converted = await asyncio.to_thread(soffice_convert, kind, data)
            ex = await asyncio.to_thread(_EXTRACTORS[SOFFICE_TARGET[kind]], converted, limits)
            ex.warnings.append(f"converted from .{kind} with LibreOffice")
            return ex
        if kind in ("zip", "tar", "gzip"):
            return await asyncio.to_thread(ex_mod.extract_archive, kind, data, limits)
        if kind in ("image", "audio", "video"):
            return ex_mod.Extracted(pages=None)
        return await asyncio.to_thread(_EXTRACTORS[kind], data, limits)

    async def _read_images(self, images, limits: ex_mod.Limits, att: Attachment):
        picked = []
        for where, data in images:
            if not where.startswith("SCAN:") and not _big_enough(data, limits.min_image_side):
                continue  # icons, bullets, spacers
            picked.append((where, data))
        if len(picked) > limits.max_images:
            att.warnings.append(f"only the first {limits.max_images} images were read")
            picked = picked[: limits.max_images]

        async def one(where, data):
            try:
                try:
                    return where, await self.reader.read(data)
                except ImageUnreadable:
                    converted = await asyncio.to_thread(image_to_png_with_ffmpeg, data)  # HEIC/AVIF and friends
                    if converted is None:
                        raise
                    return where, await self.reader.read(converted)
            except ImageUnreadable as exc:
                att.warnings.append(f"{where}: image could not be read ({exc})")
                att.level_floor = max(att.level_floor, Level.CONFIDENTIAL)  # unknown content: assume sensitive
                return where, None

        results = await asyncio.gather(*(one(w, d) for w, d in picked))
        floors = self.policy.current().visual_floors
        for _, result in results:
            if result is None:
                continue
            att.images_read += 1
            if not result.verified:
                att.warnings.append("vision model unavailable: images read with OCR only")
                att.level_floor = max(att.level_floor, Level.CONFIDENTIAL)
            for element, present in result.elements.items():
                if present:
                    att.elements[element] = att.elements.get(element, 0) + 1
                    att.level_floor = max(att.level_floor, floors.get(element, Level.OPEN))
        return results

    async def _media(self, kind: str, data: bytes, limits: ex_mod.Limits, att: Attachment) -> list[str]:
        duration = await asyncio.to_thread(media_duration, data)
        att.pages, att.unit = (int(duration) if duration else None), "seconds"
        blocks = []
        if duration and duration > limits.max_media_seconds:
            att.warnings.append(f"only the first {limits.max_media_seconds // 60} minutes were transcribed")
        samples = await asyncio.to_thread(decode_audio, data, limits.max_media_seconds)
        if samples is not None and len(samples) > 1600:
            transcript, lang = await asyncio.to_thread(self.transcriber.transcribe, samples)
            blocks.append(f"[Transcript, language: {lang}]\n{transcript or '(no speech detected)'}")
        elif kind == "audio":
            raise AttachmentError(422, "SH_DOC_UNREADABLE", "the audio could not be decoded")
        if kind == "video":
            frames = await asyncio.to_thread(video_frames, data, duration)
            for where, result in await self._read_images(frames, limits, att):
                if result is not None:
                    blocks.append(_image_block(where, result))
        return blocks

    def _apply_labels(self, att: Attachment, ex: ex_mod.Extracted) -> None:
        guid_map = self.policy.current().msip_labels
        for guid, name, source in ex.labels:
            level = level_for_label(guid, name, guid_map)
            if att.label is None or level > att.label:
                att.label, att.label_source = level, f'{source} "{name or guid}"'
        marked = self.policy.label_level(ex.markings_text) if ex.markings_text else None
        if marked is not None and (att.label is None or marked > att.label):
            att.label, att.label_source = marked, "marking in the document"


# ---------------------------------------------------------------- rendering


def render(att: Attachment, nested: bool = False) -> str:
    """The text block that enters the conversation (masked later by the gateway)."""
    level = att.effective_level
    size = f"{att.pages} {att.unit}" if att.pages and att.unit else ""
    facts = ", ".join(x for x in (KIND_LABELS.get(att.kind, att.kind), size) if x)
    label = ""
    if att.label is not None:
        label = f"; label: {att.label.name.title()} ({att.label_source})"
    elif level is not None and level > Level.OPEN:
        label = f"; treated as {level.name.title()} because of its visual content"
    head = f"=== {'Nested file' if nested else 'Attachment'}: {att.name} ({facts}{label}) ==="
    marker = f"[[SH-LABEL:{level.name}]]\n" if level is not None and level > Level.OPEN and not nested else ""
    return f"{marker}{head}\n{att.text}\n=== End of {att.name} ==="


def _image_block(where: str, r: ImageText) -> str:
    seen = [_ELEMENT_WORDS[e] for e in ELEMENTS if r.elements.get(e)]
    lines = [f"--- Image ({where}) ---"]
    if r.description:
        lines.append(f"Description: {r.description}")
    if r.text.strip():
        lines.append(f"Text in image:\n{r.text.strip()}")
    if seen:
        lines.append(f"Visible (pixels not sent): {', '.join(seen)}")
    if not r.verified:
        lines.append("(read with OCR only)")
    return "\n".join(lines)


def _scan_text(r: ImageText | None) -> str:
    if r is None:
        return "[scanned page: could not be read]"
    seen = [_ELEMENT_WORDS[e] for e in ELEMENTS if r.elements.get(e)]
    extra = f"\n[Visible on this page (pixels not sent): {', '.join(seen)}]" if seen else ""
    return f"[Scanned page, read locally]\n{r.text.strip()}{extra}"


def _big_enough(data: bytes, min_side: int) -> bool:
    try:
        with Image.open(io.BytesIO(data)) as im:
            return min(im.size) >= min_side
    except Exception:  # noqa: BLE001 - let the reader decide (and fall back to ffmpeg)
        return True
