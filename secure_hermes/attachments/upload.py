"""HTTP side of the asynchronous upload (interface I2); the queue itself is ``jobs.py``.

``secure_hermes.app`` authenticates the caller (the same runtime key as the synchronous
``POST /v1/documents``), takes an admission slot, and calls ``submit`` when the request asks for
the asynchronous mode (``?mode=async`` or ``Prefer: respond-async``) and ``status`` for
``GET /v1/documents/{doc_id}``. The synchronous mode and its callers are unchanged.
"""

from __future__ import annotations

import asyncio
import re

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile

from .jobs import DocumentJobs

_SESSION_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_DOC_ID_RE = re.compile(r"^doc_[0-9a-f]{24}$")


def wants_async(request: Request) -> bool:
    """True for ``?mode=async`` or a ``Prefer: respond-async`` header (RFC 7240)."""
    return (
        request.query_params.get("mode", "").lower() == "async"
        or "respond-async" in request.headers.get("prefer", "").lower()
    )


def _error(http_status: int, code: str, message: str, **extra) -> JSONResponse:
    body = {
        "error": {"type": "invalid_request_error", "code": code, "retryable": False, "message": message, "param": None}
    }
    return JSONResponse({**body, **extra}, status_code=http_status)


async def submit(request: Request, jobs: DocumentJobs, owner: str, max_bytes: int) -> JSONResponse:
    """Queue one uploaded file: 202 with its ids, 409 for a duplicate in the same session."""
    form = await request.form()
    files = [f for f in [*form.getlist("file"), *form.getlist("files")] if isinstance(f, UploadFile)]
    if len(files) != 1:
        return _error(400, "SH_ONE_FILE", "the asynchronous upload takes exactly one file, in the 'file' field")
    session = request.headers.get("x-sh-session") or str(form.get("session_id") or "") or "-"
    if session != "-" and not _SESSION_RE.match(session):
        return _error(400, "SH_SESSION_REQUIRED", "invalid session id")
    upload = files[0]
    name = upload.filename or "upload"
    data = await upload.read(max_bytes + 1)
    if len(data) > max_bytes:
        return _error(413, "SH_DOC_TOO_LARGE", f"{name}: over the {max_bytes // 1_000_000} MB limit")
    if not data:
        return _error(422, "SH_DOC_EMPTY", f"{name}: the file is empty.")
    view, created = await asyncio.to_thread(jobs.submit, owner, session, name, data)
    jobs.wake()
    if not created:
        return _error(
            409,
            "SH_DOC_DUPLICATE",
            f"{name} was already uploaded in this session",
            doc_id=view["doc_id"],
            job_id=view["job_id"],
            status=view["status"],
        )
    return JSONResponse(view, status_code=202, headers={"Location": f"/v1/documents/{view['doc_id']}"})


async def status(jobs: DocumentJobs, owner: str, doc_id: str) -> JSONResponse:
    """The job's state; when it ended, its document (200) or its error with the error's own status."""
    view = await asyncio.to_thread(jobs.get, owner, doc_id) if _DOC_ID_RE.match(doc_id) else None
    if view is None:
        return _error(404, "SH_DOC_NOT_FOUND", "no such document")
    if view["status"] == "expired":
        return _error(
            410,
            "SH_DOC_EXPIRED",
            "the document service restarted or the 24-hour retention passed before this document was read; "
            "upload it again",
            doc_id=doc_id,
            job_id=view["job_id"],
            status="expired",
        )
    if view["status"] == "blocked":
        e = view["error"]
        return JSONResponse(
            {
                "error": {
                    "type": "policy_block",
                    "code": e["code"],
                    "retryable": e["status"] == 503,
                    "message": e["message"],
                    "param": None,
                },
                "doc_id": doc_id,
                "job_id": view["job_id"],
                "status": "blocked",
            },
            status_code=int(e["status"]),
        )  # fmt: skip
    return JSONResponse(view)
