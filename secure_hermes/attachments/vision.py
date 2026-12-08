"""Local image reading (architecture §D step 4): transcription, description and visual elements.

The architecture runs PaddleOCR, EgoBlur, OWLv2 and a Qwen3.5-9B caption pass on the GPU host.
Here the local vision model is Core42 ``gpt-4o`` (ADR-6, ADR-17). It returns, in one
schema-checked call, the exact text in the image, a description that does not identify anyone,
and flags for faces, signatures, stamps, logos, identity documents, licence plates and
handwriting. Tesseract 5 (English + Arabic) is the offline fallback when the vision model is
unavailable. The cloud model never receives the image: only this text, after masking. In this
build the image does reach Core42, the stand-in for the on-prem model (ADR-6); with vLLM on the
GPU host it would not leave the organisation.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from PIL import Image, ImageOps, UnidentifiedImageError

log = logging.getLogger(__name__)

# (deployment, request body, timeout in seconds) -> the chat-completions response
Complete = Callable[[str, dict, float], Awaitable[dict]]

ELEMENTS = (
    "faces",
    "signatures",
    "stamps_or_seals",
    "logos_or_emblems",
    "identity_documents",
    "licence_plates",
    "handwriting",
)
Image.MAX_IMAGE_PIXELS = 60_000_000  # decompression-bomb guard (about 7,700 × 7,700)

_SYSTEM = (
    "You convert images to text for a redaction system inside a government entity. "
    "1) Transcribe ALL visible text exactly, in reading order, in its original language and script, keeping digits, "
    "names, numbers and punctuation as written. Do not translate or summarise. "
    "2) Describe what the image shows (document type, layout, tables, charts, objects, people's roles or actions) in "
    "2-4 sentences, without identifying any real person by name, face or appearance. "
    "3) Set each element flag to true only if it is visible. Reply with JSON only."
)
_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["text_in_image", "description", "elements"],
    "properties": {
        "text_in_image": {"type": "string"},
        "description": {"type": "string"},
        "elements": {
            "type": "object",
            "additionalProperties": False,
            "required": list(ELEMENTS),
            "properties": {e: {"type": "boolean"} for e in ELEMENTS},
        },
    },
}


class ImageUnreadable(RuntimeError):
    """Neither the vision model nor OCR could read the image."""


@dataclass
class ImageText:
    """What was read from one image: its text, a description, visual-element flags and which reader ran."""

    text: str
    description: str
    elements: dict[str, bool] = field(default_factory=dict)
    source: str = "vlm"  # "vlm" or "ocr"
    verified: bool = True  # False when only OCR ran, so visual elements are unknown
    latency_ms: float = 0.0


def normalise_image(data: bytes, max_side: int = 2000, formats: tuple[str, ...] | None = None) -> bytes:
    """Decode, apply EXIF orientation, drop all metadata (EXIF can hold GPS), downscale, re-encode as PNG.

    ``formats`` limits the decoders Pillow may use: the gateway process, which gets pictures only
    as PNG from the isolated parse worker, decodes PNG and nothing else.
    """
    try:
        with Image.open(io.BytesIO(data), formats=formats) as im:
            im.seek(0)  # first frame of GIF/TIFF
            rgb = ImageOps.exif_transpose(im).convert("RGB")
            rgb.thumbnail((max_side, max_side))
            out = io.BytesIO()
            rgb.save(out, "PNG")
            return out.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError) as exc:
        raise ImageUnreadable(f"not a readable image ({type(exc).__name__})") from exc


class ImageReader:
    """Reads an image into its text, a description and its visual elements with the local vision
    model, falling back to offline OCR. Calls go through the local-model client (``complete``), the
    one holder of the Core42 key; results are cached by content hash."""

    def __init__(
        self,
        complete: Complete,
        deployment: str,
        *,
        timeout_s: float = 45.0,
        ocr_langs: str = "eng+ara",
        cache_size: int = 512,
        max_parallel: int = 4,
    ):
        self._complete = complete
        self.deployment = deployment
        self._timeout = timeout_s
        self._ocr_langs = ocr_langs
        self._cache: OrderedDict[str, ImageText] = OrderedDict()
        self._cache_size = cache_size
        self._sem = asyncio.Semaphore(max_parallel)
        self._formats: tuple[str, ...] | None = None  # any decoder, until bound to the parse worker
        self._ocr_runner: Callable[[bytes, str], str] | None = None

    def use_isolated_parsing(self, ocr_runner: Callable[[bytes, str], str]) -> None:
        """Pictures now arrive as PNG from the isolated parse worker: decode PNG only here, and run
        the OCR fallback (Tesseract) in the worker too, through ``ocr_runner(png, langs)``."""
        self._formats = ("PNG",)
        self._ocr_runner = ocr_runner

    async def aclose(self) -> None:
        """Nothing to close: the HTTP client belongs to the local model."""

    async def read(self, data: bytes) -> ImageText:
        """Read one image. Cached by content hash, so history resent each turn is read once."""
        key = hashlib.sha256(data).hexdigest()
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        png = normalise_image(data, formats=self._formats)
        async with self._sem:
            t0 = time.perf_counter()
            try:
                result = await self._vlm(png)
            except Exception as exc:  # any VLM failure falls back to offline OCR
                log.warning("vision model unavailable (%s); falling back to OCR", type(exc).__name__)
                text = await asyncio.to_thread(self._ocr, png)
                if not text.strip():
                    raise ImageUnreadable("the vision model is unavailable and OCR found no text") from exc
                result = ImageText(text=text, description="", source="ocr", verified=False)
            result.latency_ms = (time.perf_counter() - t0) * 1000
        self._cache[key] = result
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return result

    async def _vlm(self, png: bytes) -> ImageText:
        body = {
            "messages": [
                {"role": "system", "content": _SYSTEM},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Convert this image."},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": "data:image/png;base64," + base64.b64encode(png).decode(),
                                "detail": "high",
                            },
                        },
                    ],
                },
            ],
            "temperature": 0,
            "max_tokens": 2000,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "image", "strict": True, "schema": _SCHEMA},
            },
        }
        choice = (await self._complete(self.deployment, body, self._timeout))["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise ValueError(f"vision output truncated ({choice.get('finish_reason')})")
        parsed = json.loads(choice["message"]["content"])
        return ImageText(
            text=parsed["text_in_image"],
            description=parsed["description"],
            elements={e: bool(parsed["elements"].get(e)) for e in ELEMENTS},
        )

    def _ocr(self, png: bytes) -> str:
        if self._ocr_runner is not None:
            return self._ocr_runner(png, self._ocr_langs)
        return ocr_png(png, self._ocr_langs)


def ocr_png(png: bytes, langs: str) -> str:
    """Tesseract OCR of one PNG, or "" when Tesseract or its language data is missing."""
    try:
        import pytesseract

        with Image.open(io.BytesIO(png), formats=["PNG"]) as im:
            return pytesseract.image_to_string(im, lang=langs)
    except Exception as exc:  # noqa: BLE001 - missing binary or language data
        log.warning("OCR unavailable: %s", type(exc).__name__)
        return ""
