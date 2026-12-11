"""
title: Secure Hermes
id: secure_hermes
author: Secure Hermes
version: 1.0.0
license: MIT
description: Hermes Agent behind the Secure Hermes privacy gateway. Sensitive values are masked on this machine before any cloud model sees them and restored in the answer. Shows the model's thinking, the agent's steps, a privacy receipt (level, lane, what was masked, exactly what the cloud model saw) and the files the agent wrote.
"""

# This file is an Open WebUI "pipe" function (ADR-32). `make up` installs it into Open WebUI from
# this path (scripts/webui_setup.py); edit it here, not in Open WebUI's function editor. It talks
# to one service only: the Secure Hermes portal's service API on 127.0.0.1 (secure_hermes/portal),
# with the portal's service key. It holds no provider key and no gateway key, and it never calls
# a model itself: every model call goes portal -> Hermes -> gateway, where it is masked. Before it
# sends the key or any of the user's text, it asks the portal to prove it holds the key
# (/api/service/hello): if the portal is down, another server on the same port gets nothing.
#
# Background tasks Open WebUI would send to a model (titles, tags, follow-ups, queries) are
# answered here without any model call, so nothing about a chat leaves for them.

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import html
import json
import re
import secrets
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

SOVEREIGN_FILTER_ID = "secure_hermes_sovereign"
MAX_FILES_PER_UPLOAD = 10
_CHAT_ID_OK = re.compile(r"^[A-Za-z0-9-]{1,47}$")
_DETAILS = re.compile(r"<details\b[^>]*>.*?</details>\s*", re.S | re.I)
_DATA_URL = re.compile(r"^data:(?P<mime>[\w.+-]+/[\w.+-]+);base64,(?P<data>.+)$", re.S)
_LEVELS = ["OPEN", "CONFIDENTIAL", "SENSITIVE", "SECRET"]
_LEVEL_NAMES = {
    "OPEN": "Open",
    "CONFIDENTIAL": "Confidential",
    "SENSITIVE": "Sensitive",
    "SECRET": "Secret",
}
_TYPE_NAMES = {
    "PERSON": "people",
    "ORG": "organisations",
    "LOC": "places",
    "CODENAME": "codenames",
    "ID": "IDs",
    "IBAN": "IBANs",
    "TRN": "tax numbers",
    "CONTACT": "contacts",
    "AMOUNT": "amounts",
    "DATE": "dates",
    "ENCODED": "encoded values",
}
_TYPE_ONE = {
    "PERSON": "person",
    "ORG": "organisation",
    "LOC": "place",
    "CODENAME": "codename",
    "ID": "ID",
    "IBAN": "IBAN",
    "TRN": "tax number",
    "CONTACT": "contact",
    "AMOUNT": "amount",
    "DATE": "date",
    "ENCODED": "encoded value",
}
_REASONS = {
    "policy": "policy for this level",
    "user_requested_local": "Sovereign was on",
    "kill_switch": "egress kill switch",
    "classifier_unavailable": "classifier unavailable (failed closed)",
    "classifier_invalid": "classifier could not judge it (failed closed)",
    "detector_unavailable": "detector unavailable (failed closed)",
    "provider_unavailable": "cloud model unavailable",
    "sanitize_timeout": "masking took too long (failed closed)",
    "vault_error": "token vault unavailable (failed closed)",
    "guard_hit": "egress guard stopped it (failed closed)",
    "guard_hit_final": "egress guard stopped it (failed closed)",
    "guard_timeout": "egress guard took too long (failed closed)",
    "guard_unavailable": "egress guard unavailable (failed closed)",
    "low_confidence": "classifier unsure, treated as Secret (kept on this machine)",
    "residual_check_failed": "re-identification check unavailable (kept local)",
    "residual_risk": "masked text still too identifying (kept local)",
    "images_not_redacted": "images are not sent to the cloud",
}
_TOOL_WORDS = {
    "read_file": "Reading",
    "write_file": "Writing",
    "patch": "Editing",
    "search_files": "Searching files",
    "todo": "Planning",
    "mcp_secure_docs_read_document": "Reading document",
    "mcp_secure_docs_list_documents": "Listing documents",
    "mcp_secure_files_make_file": "Making",
    "skill_view": "Reading the skill",
    "skills_list": "Looking up skills",
}


def answer_digest(text: str) -> str:
    """SHA-256 of an answer's visible text (reasoning blocks dropped, whitespace collapsed): what a
    draft records, so approving edited text can be told apart. The review action computes the same."""
    visible = " ".join(_DETAILS.sub(" ", text or "").split())
    return hashlib.sha256(visible.encode("utf-8")).hexdigest()


def user_id_for(external_id: str) -> str:
    """The same mapping as secure_hermes.sessions.user_id_for: a short, path-safe user id."""
    return "u" + hashlib.sha256(f"user:{external_id}".encode()).hexdigest()[:15]


def conversation_id(chat_id: str | None, messages: list[dict]) -> str:
    """A gateway-safe id for an Open WebUI chat. Temporary chats ("local:…") and anything else
    that is not a plain id get a stable id derived from the chat id or the first message."""
    if chat_id and _CHAT_ID_OK.match(chat_id):
        return chat_id
    seed = chat_id or next((_text(m.get("content")) for m in messages if m.get("role") == "user"), "") or "chat"
    return "t-" + hashlib.sha256(seed.encode()).hexdigest()[:20]


def _text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return content if isinstance(content, str) else ""


def _images(content: Any) -> list[str]:
    if not isinstance(content, list):
        return []
    out = []
    for p in content:
        if isinstance(p, dict) and p.get("type") == "image_url":
            url = p.get("image_url", {}).get("url") if isinstance(p.get("image_url"), dict) else p.get("image_url")
            if isinstance(url, str):
                out.append(url)
    return out


def clean_history(messages: list[dict]) -> list[dict]:
    """Only user and assistant text goes to the portal, which owns the system prompt. Rendered
    blocks Open WebUI keeps in an answer (reasoning, tool calls) are dropped from history."""
    out = []
    for m in messages:
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        text = _text(m.get("content"))
        if role == "assistant":
            text = _DETAILS.sub("", text).strip()
        if not text and role == "assistant":
            continue
        out.append({"role": role, "content": text})
    while out and out[0]["role"] == "assistant":
        out.pop(0)
    # The portal wants alternating turns ending with the user; merge any repeats.
    merged: list[dict] = []
    for m in out:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1]["content"] = f"{merged[-1]['content']}\n\n{m['content']}".strip()
        else:
            merged.append(m)
    return merged


# The gateway's placeholder shape (secure_hermes.masking.TOKEN_RE); this file runs inside Open WebUI
# and imports nothing from the package.
_TOKEN = re.compile(r"\[(PERSON|ORG|LOC|CODENAME|ID|IBAN|TRN|CONTACT|AMOUNT|DATE|ENCODED)_\d{1,4}\]")


def _distinct_masked(calls: list[dict]) -> dict[str, int]:
    """Distinct values masked in the turn, by type. Every call of an agent turn re-masks the whole
    history, so summing the calls' span counts multiplies them (the classic page once showed "491
    masked" for nine values, EVALUATION §5). Count the distinct placeholders in what left instead;
    for a call that sent nothing to the cloud, its own span counts (the largest per type)."""
    seen: dict[str, set[str]] = {}
    other: dict[str, int] = {}
    for r in calls:
        sent = [str(s.get("text") or "") for s in (r.get("sent_to_cloud") or []) if isinstance(s, dict)]
        if sent:
            for m in _TOKEN.finditer("\n".join(sent)):
                seen.setdefault(m.group(1), set()).add(m.group(0))
        else:
            for ty, n in (r.get("masked_spans") or {}).items():
                other[ty] = max(other.get(ty, 0), int(n or 0))
    out = {ty: len(v) for ty, v in seen.items()}
    for ty, n in other.items():
        out[ty] = max(out.get(ty, 0), n)
    return {ty: n for ty, n in out.items() if n}


def summarise(receipts: list[dict]) -> dict:
    """One line's worth of the turn's receipts: highest level, lane, what was masked, cost, time."""
    calls = [r for r in receipts if isinstance(r, dict)]
    if not calls:
        return {}
    level = max((r.get("level") or "OPEN" for r in calls), key=lambda lv: _LEVELS.index(lv) if lv in _LEVELS else 0)
    models = [str(r.get("model") or "") for r in calls]
    local = [m for m in models if m.startswith("local:")]
    on_device = any(m.startswith("local:device") for m in models)
    lane = "on-device" if on_device else ("local" if local and len(local) == len(models) else "cloud")
    if local and not on_device and len(local) != len(models):
        lane = "cloud + local"
    errors = list(dict.fromkeys(str(r["error_code"]) for r in calls if r.get("error_code")))
    sent = [s for r in calls for s in (r.get("sent_to_cloud") or [])]
    if errors and not any(models) and not sent:
        # No model answered and nothing left: the turn was refused (e.g. a Sovereign turn while the
        # on-device model is down). Without this the missing model ids read as the cloud lane.
        lane = "refused"
    masked = _distinct_masked(calls)
    reasons = sorted({str(r["reason"]) for r in calls if r.get("reason")})
    sources = sorted({str(r["level_source"]) for r in calls if r.get("level_source")})
    durations = [r.get("duration_ms") for r in calls if isinstance(r.get("duration_ms"), (int, float))]
    return {
        "level": level,
        "lane": lane,
        "models": sorted({m for m in models if m}),
        "masked": masked,
        "masked_total": sum(masked.values()),
        "calls": len(calls),
        "cost": sum(float(r.get("cost_usd") or 0) for r in calls),
        "tokens_in": sum(int(r.get("input_tokens") or 0) for r in calls),
        "tokens_out": sum(int(r.get("output_tokens") or 0) for r in calls),
        "model_ms": sum(durations),
        "reasons": reasons,
        "level_sources": sources,
        "errors": errors,
        "sent": sent,
        "requests": [str(r["request_id"]) for r in calls if r.get("request_id")],
    }


def status_line(s: dict, wall_s: float, draft: bool = False) -> str:
    """The status line under the answer, e.g. 'Confidential · 7 values masked · cloud · US$0.0012 · 4.1 s'.

    ``draft``: the answer awaits the user's review (architecture §F "Human approval")."""
    if not s:
        return f"Answered in {wall_s:.1f} s"
    lane = {"cloud": "masked → cloud model", "local": "local lane only", "on-device": "on this device only"}.get(
        s["lane"], s["lane"]
    )
    n = s["masked_total"]
    masked = f"{n} value{'s' if n != 1 else ''} masked" if n else "nothing to mask"
    if s["lane"] == "refused":
        return f"🔒 {_LEVEL_NAMES.get(s['level'], s['level'])} · not answered · nothing was sent to a model · {wall_s:.1f} s"
    parts = [_LEVEL_NAMES.get(s["level"], s["level"]), masked, lane]
    if s["cost"]:
        parts.append(f"US${s['cost']:.4f}")
    parts.append(f"{wall_s:.1f} s")
    if draft:
        parts.append("draft: review with ✓ below")
    return "🔒 " + " · ".join(parts)


_LOCAL_PARTIES = {
    "core42": "Core42 (UAE)",
    "foundry": "Azure AI Foundry (UAE North)",
    "offline": "a simulated model",
}


def _local_party(models: list[str]) -> str:
    """Where the local-lane models of a turn run, from their ids (``local:<provider>:<name>``)."""
    parties = sorted({_LOCAL_PARTIES.get(m.split(":")[1], "") for m in models if m.count(":") >= 2} - {""})
    return " and ".join(parties) or "the local-lane model"


def receipt_html(s: dict, wall_s: float) -> str:
    """The privacy receipt as a small self-contained card (Open WebUI shows it in a sandboxed frame)."""
    e = html.escape
    lane_note = {
        "cloud": "Sensitive values were replaced with tokens on this machine; the cloud model saw only the masked "
        "text below, and the answer was restored here.",
        "local": f"Answered on the local lane by {_local_party(s.get('models', []))}, which received the request "
        "as written (not masked). The cloud lane was not used.",
        "on-device": "Answered on this device: nothing left this machine.",
        "cloud + local": "Some calls went to the cloud model (masked), others stayed on the local lane.",
        "refused": "This turn was not answered: it may not go to the cloud lane and no local model that may "
        "answer it was available. Nothing was sent to any model.",
    }.get(s.get("lane", ""), "")
    chips = (
        "".join(
            f'<span class="chip">{e(str(n))} {e((_TYPE_ONE if n == 1 else _TYPE_NAMES).get(t, t.lower()))}</span>'
            for t, n in sorted(s.get("masked", {}).items(), key=lambda kv: -kv[1])
        )
        or '<span class="chip muted">nothing masked</span>'
    )
    why = ", ".join(_REASONS.get(r, r) for r in s.get("reasons", [])) or "—"
    src = ", ".join(s.get("level_sources", [])) or "—"
    sent = s.get("sent") or []
    sent_html = "".join(
        f'<div class="msg"><b>{e(str(m.get("role", "")))}</b><pre>{e(str(m.get("text", "")))}</pre></div>'
        for m in sent[-8:]
    )
    sent_block = (
        f"<details><summary>What the cloud model saw ({len(sent)} message{'s' if len(sent) != 1 else ''})</summary>"
        f"{sent_html}</details>"
        if sent
        else "<p class='muted'>Nothing was sent to the cloud model for this answer.</p>"
    )
    errors = "".join(f'<span class="chip warn">{e(c)}</span>' for c in s.get("errors", []))
    level = s.get("level", "OPEN")
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
:root {{ --bg:#fff; --fg:#1f2328; --muted:#656d76; --line:#d8dee4; --chip:#f2f4f7; --accent:#0f766e;
  --lv-OPEN:#2563eb; --lv-CONFIDENTIAL:#b45309; --lv-SENSITIVE:#c2410c; --lv-SECRET:#b91c1c; --warn:#b91c1c; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#171717; --fg:#e6e6e6; --muted:#9aa0a6; --line:#333;
  --chip:#262626; --accent:#2dd4bf; --lv-OPEN:#60a5fa; --lv-CONFIDENTIAL:#fbbf24; --lv-SENSITIVE:#fb923c;
  --lv-SECRET:#f87171; --warn:#f87171; }} }}
html,body {{ margin:0; background:transparent; color:var(--fg);
  font:13px/1.45 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans Arabic",sans-serif; }}
.card {{ border:1px solid var(--line); border-radius:12px; padding:12px 14px; background:var(--bg); }}
.top {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom:6px; }}
.title {{ font-weight:600; display:flex; gap:6px; align-items:center; }}
.lv {{ font-weight:600; color:var(--lv-{e(level)}); border:1px solid currentColor; border-radius:999px; padding:1px 8px; }}
.lane {{ color:var(--accent); font-weight:600; }}
.chip {{ display:inline-block; background:var(--chip); border-radius:999px; padding:1px 8px; margin:2px 4px 2px 0; }}
.chip.warn {{ color:var(--warn); }}
.muted {{ color:var(--muted); }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(120px,1fr)); gap:6px 12px; margin:8px 0; }}
.grid div small {{ display:block; color:var(--muted); }}
details {{ margin-top:6px; }} summary {{ cursor:pointer; color:var(--accent); }}
.msg {{ margin-top:6px; }} .msg b {{ font-size:11px; text-transform:uppercase; color:var(--muted); }}
pre {{ white-space:pre-wrap; word-break:break-word; background:var(--chip); border-radius:8px; padding:8px;
  margin:4px 0 0; max-height:260px; overflow:auto; font:12px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace; }}
p {{ margin:6px 0 0; }}
</style></head><body><div class="card">
<div class="top"><span class="title">🔒 Privacy receipt</span><span class="lv">{e(_LEVEL_NAMES.get(level, level))}</span>
<span class="lane">{e(s.get("lane", ""))}</span>{errors}</div>
<div>{chips}</div>
<div class="grid">
<div><small>Why this level</small>{e(src)}</div>
<div><small>Why this lane</small>{e(why)}</div>
<div><small>Model calls</small>{e(str(s.get("calls", 0)))}</div>
<div><small>Cloud cost</small>US${s.get("cost", 0):.4f}</div>
<div><small>Tokens in / out</small>{e(str(s.get("tokens_in", 0)))} / {e(str(s.get("tokens_out", 0)))}</div>
<div><small>Time</small>{wall_s:.1f} s</div>
</div>
<p class="muted">{e(lane_note)}</p>
{sent_block}
</div></body></html>"""


def tool_status(tool: dict) -> str:
    """A tool step as a status line, e.g. '📖 Reading memo.pdf'."""
    name = str(tool.get("tool") or "")
    label = str(tool.get("label") or "").strip()
    emoji = str(tool.get("emoji") or "🛠️")
    word = _TOOL_WORDS.get(name, name.replace("_", " ").capitalize() or "Working")
    return f"{emoji} {word}{(' ' + label) if label else ''}"


def task_answer(task: str, messages: list[dict]) -> str:
    """Open WebUI's background tasks, answered without a model: nothing about the chat leaves."""
    first = next((_text(m.get("content")) for m in messages if m.get("role") == "user"), "")
    if "title" in task:
        words = re.sub(r"\s+", " ", first).strip().split(" ")[:7]
        return json.dumps({"title": " ".join(words)[:60] or "New chat"}, ensure_ascii=False)
    if "tags" in task:
        return json.dumps({"tags": []})
    if "follow_up" in task:
        return json.dumps({"follow_ups": []})
    if "query" in task:
        return json.dumps({"queries": []})
    return ""


class Pipe:
    """Secure Hermes models for Open WebUI: Agent (tools, files) and Chat (direct answers)."""

    class Valves(BaseModel):
        """Settings an Open WebUI admin edits: the portal's address and service key, the receipt card, the time limit and review."""

        SERVICE_URL: str = Field(
            default="http://127.0.0.1:8080", description="The Secure Hermes portal's service API (loopback)."
        )
        SERVICE_KEY: str = Field(default="", description="SH_PORTAL_SERVICE_KEY from the Secure Hermes .env.")
        SHOW_RECEIPT: bool = Field(default=True, description="Show the privacy receipt card under each answer.")
        TIMEOUT_S: int = Field(default=600, description="Longest a turn may take, in seconds.")
        REQUIRE_REVIEW: bool = Field(
            default=True,
            description="Answers stay drafts until the user approves them with the review button (audited).",
        )

    def __init__(self):
        self.valves = self.Valves()
        self.name = "Secure Hermes · "
        self._docs: OrderedDict[str, dict] = OrderedDict()  # (user, file id) -> read result
        self._client = lambda timeout: httpx.AsyncClient(timeout=timeout)  # tests replace it

    def pipes(self) -> list[dict]:
        """The two models this function offers."""
        return [{"id": "agent", "name": "Agent"}, {"id": "chat", "name": "Chat"}]

    # ------------------------------------------------------------------ helpers (Open WebUI side)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.valves.SERVICE_KEY}"}

    async def _portal_problem(self, http: httpx.AsyncClient) -> str | None:
        """None when SERVICE_URL is the portal holding our service key, else what is wrong. Asked
        before the key or any of the user's text is sent: when the portal is down, another server
        answering on its port (found on a developer laptop: a Caddy server on *:8080) must receive
        neither. The portal answers HMAC(key, nonce), so the key itself never travels here."""
        nonce = secrets.token_hex(16)
        url = self.valves.SERVICE_URL
        try:
            r = await http.get(f"{url}/api/service/hello", params={"nonce": nonce}, timeout=10.0)
        except httpx.HTTPError as exc:
            return f"no answer from {url} ({type(exc).__name__})"
        try:
            proof = str(r.json().get("proof") or "") if r.status_code == 200 else ""
        except (ValueError, AttributeError):
            proof = ""
        want = hmac.new(
            self.valves.SERVICE_KEY.encode(), f"secure-hermes-portal:{nonce}".encode(), hashlib.sha256
        ).hexdigest()
        if hmac.compare_digest(proof.encode("utf-8", "surrogatepass"), want.encode()):
            return None
        if r.status_code == 200 and proof:
            return "the portal holds a different service key (re-run `make up`)"
        return f"something other than the Secure Hermes portal answers at {url} (is the portal running?)"

    async def _file_bytes(self, file_id: str, owui_user_id: str) -> tuple[str, bytes] | None:
        """A file the user uploaded to Open WebUI: its name and bytes, only if it is theirs."""
        try:
            from open_webui.models.files import Files
            from open_webui.storage.provider import Storage
        except ImportError:  # outside Open WebUI (tests)
            return None
        record = await Files.get_file_by_id_and_user_id(file_id, owui_user_id)
        if record is None or not record.path:
            return None
        path = await asyncio.to_thread(Storage.get_file, record.path)
        data = await asyncio.to_thread(Path(path).read_bytes)
        return record.filename or (record.meta or {}).get("name", "upload"), data

    async def _save_output(self, name: str, data: bytes, request, owui_user: dict) -> dict | None:
        """Store a file the agent wrote in Open WebUI's own file store, owned by the user, so it is
        downloaded with Open WebUI's access control (not through the portal)."""
        try:
            import io

            from fastapi import UploadFile
            from open_webui.models.users import Users
            from open_webui.routers.files import upload_file_handler
        except ImportError:
            return None
        user = await Users.get_user_by_id(owui_user.get("id"))
        if user is None or request is None:
            return None
        upload = UploadFile(file=io.BytesIO(data), filename=name)
        item = await upload_file_handler(
            request, file=upload, metadata={"source": "secure-hermes-agent"}, process=False, user=user
        )
        fid = item.get("id") if isinstance(item, dict) else item.id
        return {
            "type": "file",
            "id": fid,
            "name": name,
            "url": f"/api/v1/files/{fid}/content",
            "size": len(data),
            "status": "uploaded",
        }

    # ------------------------------------------------------------------ attachments

    async def _read_attachments(
        self, http: httpx.AsyncClient, uid: str, files: list[tuple[str, str, bytes]], sovereign: bool = False
    ) -> tuple[list[dict], list[str]]:
        """Read new files through the portal (the gateway's local document service). Returns the
        read results and any error lines to show. ``sovereign``: read on this machine only (images
        by the on-device model, never by the local lane's vision model at a provider)."""
        results, errors = [], []
        for i in range(0, len(files), MAX_FILES_PER_UPLOAD):
            batch = files[i : i + MAX_FILES_PER_UPLOAD]
            form = [("files", (name, data, "application/octet-stream")) for _, name, data in batch]
            try:
                r = await http.post(
                    f"{self.valves.SERVICE_URL}/api/upload",
                    files=form,
                    data={"sovereign": "1"} if sovereign else None,
                    headers=self._headers(),
                    timeout=600,
                )
            except httpx.HTTPError as exc:
                errors.append(f"Could not read the attachments locally ({type(exc).__name__}).")
                continue
            if r.status_code != 200:
                errors.append(f"Could not read the attachments locally (HTTP {r.status_code}).")
                continue
            # The portal relays the gateway's POST /v1/documents: {"documents": [{name, kind, label, text}
            # or {name, error: {code, message}}]}, one per file, in order.
            for (key, name, _), got in zip(batch, r.json().get("documents", []), strict=False):
                got = {**got, "name": got.get("name") or name}
                if err := got.get("error"):
                    msg = str(err.get("message") if isinstance(err, dict) else err)
                    errors.append(msg if msg.startswith(name) else f"{name}: {msg}")  # most messages name the file
                    continue
                self._docs[f"{uid}:{key}"] = got
                self._docs.move_to_end(f"{uid}:{key}")
                results.append(got)
        while len(self._docs) > 256:
            self._docs.popitem(last=False)
        return results, errors

    async def _attachments(
        self,
        http: httpx.AsyncClient,
        body: dict,
        files: list[dict],
        owui_user_id: str,
        uid: str,
        sovereign: bool = False,
    ) -> tuple[list[dict], list[str]]:
        """Every attachment of the chat (files from any message, and images in the last user message),
        read locally once and remembered, so later turns still see them."""
        wanted: OrderedDict[str, dict] = OrderedDict()
        for item in [*(files or []), *[f for m in body.get("messages", []) for f in (m.get("files") or [])]]:
            if not isinstance(item, dict):
                continue
            fid = item.get("id") or (item.get("file") or {}).get("id")
            if fid and item.get("type", "file") in ("file", "image", "doc") and fid not in wanted:
                wanted[fid] = item
        todo: list[tuple[str, str, bytes]] = []
        for fid in wanted:
            if f"{uid}:{fid}" in self._docs:
                continue
            got = await self._file_bytes(fid, owui_user_id)
            if got:
                todo.append((fid, got[0], got[1]))
        last_user: dict = next((m for m in reversed(body.get("messages", [])) if m.get("role") == "user"), {})
        for n, url in enumerate(_images(last_user.get("content")), start=1):
            m = _DATA_URL.match(url)
            if not m:
                continue
            try:
                data = base64.b64decode(m.group("data"), validate=False)
            except (binascii.Error, ValueError):
                continue
            ext = m.group("mime").split("/")[-1].split("+")[0]
            key = "img-" + hashlib.sha256(data).hexdigest()[:16]
            wanted[key] = {}
            if f"{uid}:{key}" not in self._docs:
                todo.append((key, f"image-{n}.{ext}", data))
        _, errors = await self._read_attachments(http, uid, todo, sovereign) if todo else ([], [])
        docs = [self._docs[f"{uid}:{k}"] for k in wanted if f"{uid}:{k}" in self._docs]
        return docs, errors

    # ------------------------------------------------------------------ the pipe

    async def pipe(
        self,
        body: dict,
        __user__: dict | None = None,
        __metadata__: dict | None = None,
        __event_emitter__=None,
        __files__: list | None = None,
        __task__: str | None = None,
        __chat_id__: str | None = None,
        __request__=None,
    ):
        """One turn: read attachments locally, relay to Hermes through the portal, stream back."""
        meta = __metadata__ or {}
        messages = body.get("messages") or []
        if __task__:
            return task_answer(str(__task__), messages)
        return self._reviewed(body, __user__ or {}, meta, __event_emitter__, __files__ or [], __chat_id__, __request__)

    async def _reviewed(self, body, owui_user, meta, emitter, files, chat_id, request):
        """The turn, then (when it finished) its draft record and the closing status line."""
        started = time.time()
        turn: dict = {"summary": None}
        shown: list[str] = []
        async for out in self._turn(body, owui_user, meta, emitter, files, chat_id, request, turn):
            if isinstance(out, str):
                shown.append(out)
            yield out
        summary = turn["summary"]
        if summary is None:  # refused or unreachable: the turn already said so
            return
        draft = False
        message = str(meta.get("message_id") or "")
        answered = summary.get("lane") != "refused"  # a refusal is not an answer to review
        if self.valves.REQUIRE_REVIEW and answered and summary.get("requests") and message:
            draft = await self._draft(turn, message, summary["requests"], answer_digest("".join(shown)))
        await self._finish(emitter, summary, time.time() - started, draft)

    async def _draft(self, turn: dict, message: str, requests: list[str], digest: str) -> bool:
        """Record the answer as a draft awaiting review; False (the answer simply shows) on failure."""
        payload = {
            "user": turn.get("uid"),
            "conversation": turn.get("conversation"),
            "message": message,
            "verdict": "draft",
            "requests": requests[-64:],
            "answer_sha256": digest,
        }
        try:
            async with self._client(httpx.Timeout(10.0)) as http:
                r = await http.post(f"{self.valves.SERVICE_URL}/api/review", json=payload, headers=self._headers())
        except httpx.HTTPError:
            return False
        return r.status_code == 200 and bool((r.json() or {}).get("requests"))

    async def _emit(self, emitter, event: dict) -> None:
        if emitter is not None:
            try:
                await emitter(event)
            except Exception:  # noqa: BLE001 - a closed socket must not break the answer
                pass

    async def _status(self, emitter, description: str, done: bool = False, hidden: bool = False) -> None:
        await self._emit(
            emitter, {"type": "status", "data": {"description": description, "done": done, "hidden": hidden}}
        )

    async def _turn(self, body, owui_user, meta, emitter, files, chat_id, request, turn: dict | None = None):
        started = time.time()
        turn = turn if turn is not None else {}
        if not self.valves.SERVICE_KEY:
            yield "Secure Hermes is not configured: set the SERVICE_KEY valve (run `make up`)."
            return
        model = str(body.get("model") or "")
        mode = "chat" if model.endswith(".chat") else "agent"
        filter_ids = meta.get("filter_ids") or []
        sovereign = bool(meta.get("sh_sovereign")) or SOVEREIGN_FILTER_ID in filter_ids
        uid = user_id_for(str(owui_user.get("id") or "anonymous"))
        history = clean_history(body.get("messages") or [])
        if not history or history[-1]["role"] != "user":
            yield "Please write a message."
            return
        conv = conversation_id(meta.get("chat_id") or chat_id, body.get("messages") or [])
        turn.update(uid=uid, conversation=conv)
        timeout = httpx.Timeout(float(self.valves.TIMEOUT_S), connect=5.0)
        async with self._client(timeout) as http:
            problem = await self._portal_problem(http)
            if problem:
                yield f"> ⚠️ Secure Hermes is not reachable: {problem}. Nothing was sent anywhere."
                await self._status(emitter, "Secure Hermes unreachable", done=True)
                return
            await self._status(emitter, "Reading attachments on this machine…" if files else "Checking sensitivity…")
            docs, errors = await self._attachments(http, body, files, str(owui_user.get("id") or ""), uid, sovereign)
            for line in errors:
                yield f"> ⚠️ {line}\n\n"
            if docs:
                labels = ", ".join(
                    f"{d.get('name')}" + (f" (label {d['label']})" if d.get("label") else "") for d in docs[:5]
                )
                await self._status(emitter, f"📎 Read locally: {labels}", done=False)
                text = "\n\n".join(d.get("text", "") for d in docs)
                history[-1] = {
                    "role": "user",
                    "content": f"{text}\n\n{history[-1]['content'] or 'Please review the attached file(s).'}",
                }
            payload = {
                "messages": history[-60:],
                "mode": mode,
                "sovereign": sovereign,
                "user": uid,
                "conversation": conv,
                "inline": True,
            }
            await self._status(
                emitter, "Sovereign: answering on this device only…" if sovereign else "Masking locally…"
            )
            async for out in self._relay(http, payload, emitter, uid, owui_user, request, started, turn):
                yield out

    async def _relay(self, http, payload, emitter, uid, owui_user, request, started, turn: dict | None = None):
        state: dict[str, dict] = {"summary": {}}
        try:
            async with http.stream(
                "POST", f"{self.valves.SERVICE_URL}/api/chat", json=payload, headers=self._headers()
            ) as r:
                if r.status_code != 200:
                    detail = (await r.aread()).decode("utf-8", "replace")[:300]
                    yield f"Secure Hermes refused the request (HTTP {r.status_code}): {detail}"
                    await self._status(emitter, "Refused", done=True)
                    return
                if not r.headers.get("content-type", "").startswith("text/event-stream"):
                    yield "\n\n> ⚠️ Secure Hermes answered with something other than a chat stream; nothing was shown."
                    await self._status(emitter, "Unexpected answer", done=True)
                    return
                async for event in _sse(r):
                    async for out in self._on_event(event, state, http, emitter, uid, owui_user, request):
                        yield out
        except httpx.HTTPError as exc:
            yield f"\n\n> ⚠️ Secure Hermes is not reachable ({type(exc).__name__}). Nothing was sent anywhere."
            await self._status(emitter, "Secure Hermes unreachable", done=True)
            return
        if turn is not None:
            turn["summary"] = state["summary"]  # _reviewed records the draft and closes the turn
        else:
            await self._finish(emitter, state["summary"], time.time() - started)

    async def _on_event(self, event: dict, state: dict, http, emitter, uid, owui_user, request):
        """What one portal event becomes in Open WebUI: reasoning, a status line, text or files."""
        if "thinking" in event:
            delta = str((event["thinking"] or {}).get("delta") or "")
            if delta:
                yield {"choices": [{"delta": {"reasoning_content": delta}}]}
        elif "tool" in event:
            tool = event["tool"] or {}
            if tool.get("status") in (None, "running", "started"):
                await self._status(emitter, tool_status(tool))
        elif "delta" in event:
            yield str(event["delta"])
        elif "error" in event:
            yield f"\n\n> ⚠️ {event['error']}\n"
        elif "receipts" in event:
            state["summary"] = summarise(event["receipts"] or [])
        elif "files" in event:
            async for out in self._attach_outputs(http, event["files"] or [], emitter, uid, owui_user, request):
                yield out

    async def _finish(self, emitter, summary: dict, wall: float, draft: bool = False) -> None:
        """The closing status line, the privacy receipt card and the 'what the cloud saw' source."""
        await self._status(emitter, status_line(summary, wall, draft), done=True)
        if not summary:
            return
        if self.valves.SHOW_RECEIPT:
            await self._emit(emitter, {"type": "embeds", "data": {"embeds": [receipt_html(summary, wall)]}})
        if summary.get("sent"):
            await self._emit(
                emitter,
                {
                    "type": "source",
                    "data": {
                        "source": {"name": "What the cloud model saw", "id": "secure-hermes-receipt"},
                        "document": ["\n\n".join(f"[{m.get('role')}]\n{m.get('text')}" for m in summary["sent"])],
                        "metadata": [{"source": "Secure Hermes privacy receipt", "name": "masked payload"}],
                    },
                },
            )

    async def _attach_outputs(self, http, files, emitter, uid, owui_user, request):
        """Files the agent wrote this turn: copied into Open WebUI's file store and attached."""
        attached = []
        for f in files[:10]:
            path = str(f.get("path") or "")
            try:
                r = await http.get(
                    f"{self.valves.SERVICE_URL}/api/library/file",
                    params={"path": path, "user": uid},
                    headers=self._headers(),
                    timeout=60,
                )
            except httpx.HTTPError:
                continue
            if r.status_code != 200:
                continue
            item = await self._save_output(str(f.get("name") or path), r.content, request, owui_user)
            if item:
                attached.append(item)
        if attached:
            await self._emit(emitter, {"type": "files", "data": {"files": attached}})
            names = ", ".join(f"`{a['name']}`" for a in attached)
            yield f"\n\n📄 Saved {names} (attached below)."


async def _sse(response: httpx.Response):
    """The JSON events of the portal's SSE stream."""
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            try:
                event = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                yield event
