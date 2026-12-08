"""Encoder NER (GLiNER ``gliner_multi_pii-v1``), run in-process on CPU.

The architecture runs GLiNER in a separate GPU service (ner-svc). Here it is a module with the
same contract: text in, spans out, and an exception when it cannot run, so the caller can fail
closed. Long texts are split into overlapping windows because the encoder has a fixed context.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from .spans import Span

log = logging.getLogger(__name__)


class DetectorUnavailable(RuntimeError):
    """A required detector could not run. The gateway must not send anything out."""


class GlinerDetector:
    """Zero-shot NER over person, organisation and location labels (EXP-1 configuration)."""

    LABELS = {"person": "PERSON", "organization": "ORG", "location": "LOC"}
    WINDOW = 1200  # characters; well under the encoder's 384-token limit for EN and AR
    OVERLAP = 200

    def __init__(self, model_id: str, threshold: float = 0.4):
        self.model_id = model_id
        self.threshold = threshold
        self._model: Any = None  # a GLiNER model once loaded (the package has no type information)
        self._lock = threading.Lock()

    def load(self) -> None:
        """Load the model eagerly (startup), so the first request does not pay for it."""
        with self._lock:
            if self._model is None:
                try:
                    from gliner import GLiNER

                    self._model = GLiNER.from_pretrained(self.model_id)
                    log.info("GLiNER loaded: %s", self.model_id)
                except Exception as exc:  # pragma: no cover - depends on local model cache
                    raise DetectorUnavailable(f"GLiNER could not load: {exc}") from exc

    @property
    def ready(self) -> bool:
        """True once the model is loaded."""
        return self._model is not None

    def __call__(self, text: str, threshold: float | None = None) -> list[Span]:
        """Person, organisation and location spans in ``text``, with offsets into the whole text.

        Loads the model on first use; overlapping windows can report the same span twice. Raises
        DetectorUnavailable if the model cannot load or run, so callers can fail closed.
        """
        if not text.strip():
            return []
        self.load()
        threshold = self.threshold if threshold is None else threshold
        spans: list[Span] = []
        try:
            with self._lock:  # torch inference on a shared model: serialise
                for offset, window in _windows(text, self.WINDOW, self.OVERLAP):
                    ents = self._model.predict_entities(window, list(self.LABELS), threshold=threshold)
                    spans.extend(
                        Span(
                            offset + e["start"],
                            offset + e["end"],
                            self.LABELS[e["label"]],
                            "ner",
                            float(e.get("score", 0.0)),
                        )
                        for e in ents
                    )
        except Exception as exc:
            raise DetectorUnavailable(f"GLiNER inference failed: {exc}") from exc
        return spans


class DisabledNer:
    """Used only when ``SH_NER=off`` (tests, or a laptop without the model). Logged loudly."""

    ready = True

    def load(self) -> None:
        """Log a warning that NER is off; there is nothing to load."""
        log.warning("NER is DISABLED (SH_NER=off): detection recall is reduced to rules and dictionaries")

    def __call__(self, text: str, threshold: float | None = None) -> list[Span]:
        """Return no spans."""
        return []


def _windows(text: str, size: int, overlap: int):
    """Yield ``(offset, window)`` pairs, breaking at whitespace where possible."""
    if len(text) <= size:
        yield 0, text
        return
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            cut = text.rfind(" ", start + size - overlap, end)
            end = cut if cut > start else end
        yield start, text[start:end]
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
