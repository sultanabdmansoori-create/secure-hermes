"""Local converters: LibreOffice for legacy and OpenDocument formats, ffmpeg + Whisper for media.

Everything runs on this machine with no network: LibreOffice headless with a throwaway profile,
ffmpeg for decoding, and faster-whisper with a locally cached model.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from .types import AttachmentError

log = logging.getLogger(__name__)

# LibreOffice target format per source kind (converted, then parsed by the OOXML extractors).
SOFFICE_TARGET = {
    "doc": "docx",
    "rtf": "docx",
    "odt": "docx",
    "xls": "xlsx",
    "ods": "xlsx",
    "ppt": "pptx",
    "odp": "pptx",
}


def soffice_convert(kind: str, data: bytes, timeout_s: int = 120) -> bytes:
    """Convert a legacy or OpenDocument file to its OOXML equivalent with LibreOffice headless."""
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if not exe:
        raise AttachmentError(
            415, "SH_DOC_CONVERTER_MISSING", f".{kind} files need LibreOffice on the server, which is not installed."
        )
    target = SOFFICE_TARGET[kind]
    with tempfile.TemporaryDirectory(prefix="sh-soffice-") as tmp:
        src = os.path.join(tmp, f"input.{kind}")
        with open(src, "wb") as f:
            f.write(data)
        # Isolated profile: parallel-safe, no user state. as_uri() percent-encodes spaces in the path.
        profile = Path(tmp, "profile").as_uri()
        cmd = [
            exe,
            f"-env:UserInstallation={profile}",
            "--headless",
            "--norestore",
            "--nologo",
            "--convert-to",
            target,
            "--outdir",
            tmp,
            src,
        ]
        try:
            subprocess.run(cmd, capture_output=True, timeout=timeout_s, check=False)
        except subprocess.TimeoutExpired as exc:
            raise AttachmentError(422, "SH_DOC_UNREADABLE", f"converting the .{kind} file timed out") from exc
        out = os.path.join(tmp, f"input.{target}")
        if not os.path.exists(out):
            raise AttachmentError(422, "SH_DOC_UNREADABLE", f"the .{kind} file could not be converted (damaged?)")
        with open(out, "rb") as f:
            return f.read()


# ---------------------------------------------------------------- media


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise AttachmentError(415, "SH_MEDIA_CONVERTER_MISSING", "audio and video need ffmpeg on the server.")
    return exe


def media_duration(data: bytes) -> float | None:
    """Duration in seconds from ffprobe, or None when ffprobe is not installed or reports none."""
    probe = shutil.which("ffprobe")
    if not probe:
        return None
    with tempfile.NamedTemporaryFile(prefix="sh-media-", suffix=".bin") as f:
        f.write(data)
        f.flush()
        r = subprocess.run(
            [
                probe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                f.name,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return None


def decode_audio(data: bytes, max_seconds: int):
    """Decode any audio/video track to 16 kHz mono float32 samples (numpy), capped at max_seconds."""
    import numpy as np

    with tempfile.NamedTemporaryFile(prefix="sh-media-", suffix=".bin") as f:
        f.write(data)
        f.flush()
        r = subprocess.run(
            [
                _ffmpeg(),
                "-v",
                "error",
                "-i",
                f.name,
                "-t",
                str(max_seconds),
                "-vn",
                "-f",
                "s16le",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-",
            ],
            capture_output=True,
            timeout=600,
        )
    if r.returncode != 0 and not r.stdout:
        return None  # no audio track, or undecodable
    return np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768.0


def video_frames(data: bytes, duration: float | None, count: int = 4) -> list[tuple[str, bytes]]:
    """A few evenly spaced key frames as PNG, for the vision step."""
    frames = []
    times = [duration * (i + 0.5) / count for i in range(count)] if duration else [0.0]
    with tempfile.NamedTemporaryFile(prefix="sh-media-", suffix=".bin") as f:
        f.write(data)
        f.flush()
        for t in times:
            r = subprocess.run(
                [
                    _ffmpeg(),
                    "-v",
                    "error",
                    "-ss",
                    f"{t:.2f}",
                    "-i",
                    f.name,
                    "-frames:v",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "png",
                    "-",
                ],
                capture_output=True,
                timeout=120,
            )
            if r.returncode == 0 and r.stdout:
                frames.append((f"frame at {int(t) // 60:02d}:{int(t) % 60:02d}", r.stdout))
    return frames


def image_to_png_with_ffmpeg(data: bytes) -> bytes | None:
    """Fallback for image formats Pillow cannot decode (e.g. HEIC/AVIF from phones)."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    with tempfile.NamedTemporaryFile(prefix="sh-img-", suffix=".bin") as f:
        f.write(data)
        f.flush()
        r = subprocess.run(
            [exe, "-v", "error", "-i", f.name, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
            capture_output=True,
            timeout=120,
        )
    return r.stdout if r.returncode == 0 and r.stdout else None


class Transcriber:
    """Offline speech-to-text (faster-whisper, CPU int8), loaded on first use."""

    def __init__(self, model: str = "small"):
        self.model_name = model
        self._model: Any = None  # a WhisperModel once loaded (the package has no type information)
        self._lock = threading.Lock()

    def transcribe(self, samples) -> tuple[str, str]:
        """Return (timestamped transcript, detected language)."""
        with self._lock:
            if self._model is None:
                try:
                    os.environ.setdefault("HF_HUB_OFFLINE", "1")
                    from faster_whisper import WhisperModel

                    self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
                except Exception as exc:  # package or cached model missing
                    raise AttachmentError(
                        503, "SH_TRANSCRIBER_UNAVAILABLE", "local speech transcription is not available on this server"
                    ) from exc
            segments, info = self._model.transcribe(samples, beam_size=1, vad_filter=True)
            lines = [f"[{int(s.start) // 60:02d}:{int(s.start) % 60:02d}] {s.text.strip()}" for s in segments]
        return "\n".join(lines), info.language


def png_bytes(image) -> bytes:
    """Encode a PIL image as PNG bytes."""
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()
