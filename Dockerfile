# Secure Hermes gateway (CPU). GLiNER weights are baked in at build time so the container needs
# no model download at runtime (HF_HUB_OFFLINE=1).
# Base image pinned by digest (python:3.12.16-slim), so a rebuild uses the same OS layer.
FROM python:3.12.16-slim@sha256:b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30 AS base

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    HF_HOME=/opt/hf SH_HOST=0.0.0.0 SH_PORT=8787 SH_DB_PATH=/data/secure_hermes.db

# OCR fallback (English + Arabic) and media decoding for attachments. LibreOffice (legacy .doc/.xls/
# .ppt, OpenDocument, RTF) is ~600 MB and left out: those files get a clear "not supported here"
# message in the container; install libreoffice-core to enable them.
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-ara ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Dependencies first, so a code change does not reinstall PyTorch. The runtime lock has the same
# pinned versions as requirements.lock without the test and lint tools (pytest, ruff, reportlab),
# PyTorch's CPU build, the two indexes, and the SHA-256 of every file it may install: pip refuses
# any download whose hash is not listed.
COPY requirements-runtime.lock ./
RUN pip install --timeout 120 --retries 5 --require-hashes -r requirements-runtime.lock

# Pre-fetch the NER model into the image, then forbid network model loads at runtime.
RUN python -c "from gliner import GLiNER; GLiNER.from_pretrained('urchade/gliner_multi_pii-v1')" \
 && python -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')"
ENV HF_HUB_OFFLINE=1 SH_CONFIG_DIR=/app/config

COPY pyproject.toml README.md ./
COPY secure_hermes ./secure_hermes
RUN pip install --no-deps .

COPY config ./config
RUN useradd --system --uid 10001 sh && mkdir -p /data && chown sh /data
USER sh
EXPOSE 8787
HEALTHCHECK --interval=10s --timeout=3s --start-period=60s CMD python -c \
  "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8787/healthz').status==200 else 1)"
CMD ["secure-hermes"]
