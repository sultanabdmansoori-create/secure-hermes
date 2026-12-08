"""DocumentService: any attachment in, labelled plain text out (inside the trust boundary).

    bytes ─ malware scan (clamd, when configured)
          ─ isolated parse worker (no network, no keys):
              sniff ─┬─ convert (LibreOffice: .doc .xls .ppt .odt .ods .odp .rtf)
                     ├─ extract (PDF, Office, e-mail, web, data, database, text)
                     ├─ decode images (scans, embedded pictures, photos, video frames) to clean PNG
                     ├─ transcribe speech (audio, video) with local Whisper
                     └─ unpack nested files (ZIP/TAR members, e-mail attachments), recursively
          ─ this process: read the PNGs with the vision model, labels from metadata and markings,
            visual-element floors → rendered text block

The rendered block starts with ``[[SH-LABEL:LEVEL]]`` when the document carries a label or a
visual floor, so the gateway's deterministic label rule raises the turn's level. Nothing here
calls the cloud; the text is masked by the normal pipeline before anything leaves.

The split is the trust boundary inside sh-docs: everything that reads the file's content is in
``parse.py`` and runs in a worker (``isolation.py``) unless ``SH_DOC_ISOLATION=off``; this process,
which holds the vision model's key, gets only the worker's JSON, with pictures as PNG.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict

from ..levels import Level
from ..policy import Policy
from . import extract as ex_mod
from .convert import Transcriber
from .isolation import IsolatedParser
from .labels import level_for_label
from .parse import ImagePart, Parsed
from .runtime import DocsRuntime, current
from .types import KIND_LABELS, Attachment, AttachmentError, sha256
from .vision import ELEMENTS, ImageReader, ImageText, ImageUnreadable

log = logging.getLogger(__name__)

_ELEMENT_WORDS = {
    "faces": "faces",
    "signatures": "signatures",
    "stamps_or_seals": "stamps or seals",
    "logos_or_emblems": "logos or emblems",
    "identity_documents": "identity documents",
    "licence_plates": "licence plates",
    "handwriting": "handwriting",
}


class DocumentService:
    """Turns any attachment into labelled plain text, locally: scan, parse in isolation, read images.

    Limits come from the current policy on every call; ``ingest_cached`` keeps recent results by content.
    ``runtime`` (default: the process-wide one) says where parsing runs and which malware scanner is used.
    """

    def __init__(
        self,
        policy: Policy,
        reader: ImageReader,
        transcriber: Transcriber | None = None,
        cache_size: int = 128,
        *,
        runtime: DocsRuntime | None = None,
    ):
        self.policy = policy
        self.reader = reader
        self.transcriber = transcriber or Transcriber()
        self.runtime = runtime or current()
        parser = self.runtime.parser
        if isinstance(parser, IsolatedParser) and isinstance(reader, ImageReader):
            reader.use_isolated_parsing(parser.ocr)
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

    async def ingest(self, name: str, data: bytes) -> Attachment:
        """Read one file into an Attachment: text in reading order, label, visual floor and warnings.

        The bytes are scanned for malware first (when clamd is configured), then parsed by the
        isolated worker. Archive members and e-mail attachments are read recursively up to
        ``parse.MAX_DEPTH`` and their labels and floors carry up to this file; one that fails is
        skipped with a warning. An image that cannot be read raises the floor to Confidential.
        Raises AttachmentError when the file itself is too large, malware, of a refused type or
        unreadable, and when the scanner or the worker fails (fail closed, FR4).
        """
        limits = self.limits()
        if len(data) > limits.max_bytes:
            raise AttachmentError(
                413,
                "SH_DOC_TOO_LARGE",
                f"{name}: {len(data) / 1e6:.1f} MB is over the {limits.max_bytes / 1e6:.0f} MB limit",
            )
        t0 = time.perf_counter()
        if self.runtime.scanner is not None:
            await self.runtime.scanner.check(name, data)
        parsed = await self.runtime.parser.parse(name, data, limits, self.transcriber)
        att = await self._assemble(parsed, limits)
        log.info(
            "ingested %s (%s, %d chars, %d images) in %.0f ms",
            att.kind,
            att.sha256[:12],
            len(att.text),
            att.images_read,
            (time.perf_counter() - t0) * 1000,
        )
        return att

    # ---------------------------------------------------------------- steps

    async def _assemble(self, p: Parsed, limits: ex_mod.Limits) -> Attachment:
        """The trusted half: read the pictures, carry nested files up, apply labels and floors."""
        att = Attachment(name=p.name, kind=p.kind, sha256=p.sha256, size=p.size)
        att.pages, att.unit, att.warnings = p.pages, p.unit, list(p.warnings)
        blocks = list(p.blocks)

        # Images: scanned pages replace their placeholder; other images follow the text.
        for where, result in await self._read_images(p.images, att):
            if where.startswith("SCAN:"):
                page = where.split(":", 1)[1]
                blocks = [b.replace(f"{{{{SCAN:{page}}}}}", _scan_text(result)) for b in blocks]
            elif result is not None:
                blocks.append(_image_block(where, result))
        blocks = [re.sub(r"\{\{SCAN:\d+\}\}", "[scanned page: not read]", b) for b in blocks]

        # Speech in audio and video, then the video's key frames.
        if p.transcript is not None:
            blocks.append(p.transcript)
        for where, result in await self._read_images(p.frames, att):
            if result is not None:
                blocks.append(_image_block(where, result))

        # Nested files: archive members and e-mail attachments.
        for child_p in p.children:
            if child_p.error is not None:
                att.warnings.append(f"skipped {child_p.error['message']}")
                continue
            child = await self._assemble(child_p, limits)
            self._carry_up(att, child)
            blocks.append(render(child, nested=True))

        self._apply_labels(att, p.labels, p.markings_text)
        text = "\n\n".join(b for b in blocks if b and b.strip())
        if len(text) > limits.max_text_chars:
            att.warnings.append(f"text truncated to the first {limits.max_text_chars:,} characters")
            text = text[: limits.max_text_chars]
        att.text = text
        return att

    @staticmethod
    def _carry_up(att: Attachment, child: Attachment) -> None:
        """A nested file's parts, elements, warnings, label and floor count for the file holding it."""
        att.parts.append(child.name)
        for k, v in child.elements.items():
            att.elements[k] = att.elements.get(k, 0) + v
        att.images_read += child.images_read
        att.warnings += [f"{child.name}: {w}" for w in child.warnings]
        if child.label is not None and (att.label is None or child.label > att.label):
            att.label, att.label_source = child.label, f"{child.label_source} in {child.name}"
        att.level_floor = max(att.level_floor, child.level_floor)

    async def _read_images(self, parts: list[ImagePart], att: Attachment) -> list[tuple[str, ImageText | None]]:
        def unread(where: str, why: str) -> tuple[str, None]:
            att.warnings.append(f"{where}: image could not be read ({why})")
            att.level_floor = max(att.level_floor, Level.CONFIDENTIAL)  # unknown content: assume sensitive
            return where, None

        async def one(part: ImagePart):
            if part.png is None:
                return unread(part.where, part.error or "not decodable")
            try:
                return part.where, await self.reader.read(part.png)
            except ImageUnreadable as exc:
                return unread(part.where, str(exc))

        results = await asyncio.gather(*(one(p) for p in parts))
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

    def _apply_labels(self, att: Attachment, labels: list, markings_text: str) -> None:
        guid_map = self.policy.current().msip_labels
        for guid, name, source in labels:
            level = level_for_label(guid, name, guid_map)
            if att.label is None or level > att.label:
                att.label, att.label_source = level, f'{source} "{name or guid}"'
        marked = self.policy.label_level(markings_text) if markings_text else None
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
