"""
title: Review answer
id: secure_hermes_review
author: Secure Hermes
version: 1.0.0
license: MIT
description: Human approval for Secure Hermes answers. An answer is a draft until you approve it (edits you made first are recorded as edits), or you can ask for a local answer instead, made without the cloud model. Each verdict goes into the gateway's hash-chained audit log as ids and hashes, never text.
"""

# An Open WebUI "action" function (ADR-32, architecture §F "Human approval"): two buttons under each
# Secure Hermes answer. `make up` installs it from this path (scripts/webui_setup.py) and attaches it
# to the Secure Hermes models. Like the pipe, it talks only to the portal's service API on loopback,
# after the portal proves it holds the service key; it holds no provider or gateway key.
#
# Approving never authorises egress: Secret egress needs a task type the data owner approved in
# policy, never a click. "Ask for a local answer" asks the same question again with Sovereign on,
# so the answer is made on the local lane and nothing goes to the cloud model.

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from typing import Any

import httpx
from pydantic import BaseModel, Field

_DETAILS = re.compile(r"<details\b[^>]*>.*?</details>\s*", re.S | re.I)
_CHAT_ID_OK = re.compile(r"^[A-Za-z0-9-]{1,47}$")

CHECK_ICON = (
    "data:image/svg+xml;base64,"
    "PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSJj"
    "dXJyZW50Q29sb3IiIHN0cm9rZS13aWR0aD0iMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0"
    "aCBkPSJNNSAxMmw1IDUgOS0xMCIvPjwvc3ZnPg=="
)
SHIELD_ICON = (
    "data:image/svg+xml;base64,"
    "PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSJj"
    "dXJyZW50Q29sb3IiIHN0cm9rZS13aWR0aD0iMS44IiBzdHJva2UtbGluZWNhcD0icm91bmQiIHN0cm9rZS1saW5lam9pbj0icm91bmQiPjxw"
    "YXRoIGQ9Ik0xMiAzbDcgM3Y1YzAgNC41LTMgOC4zLTcgMTAtNC0xLjctNy01LjUtNy0xMFY2eiIvPjwvc3ZnPg=="
)


def answer_digest(text: str) -> str:
    """The same digest as the pipe's: visible text, reasoning blocks dropped, whitespace collapsed."""
    visible = " ".join(_DETAILS.sub(" ", text or "").split())
    return hashlib.sha256(visible.encode("utf-8")).hexdigest()


def user_id_for(external_id: str) -> str:
    """The same mapping as the pipe's (and secure_hermes.sessions.user_id_for)."""
    return "u" + hashlib.sha256(f"user:{external_id}".encode()).hexdigest()[:15]


def _text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return content if isinstance(content, str) else ""


def conversation_id(chat_id: str | None, messages: list[dict]) -> str:
    """The same gateway-safe chat id as the pipe's."""
    if chat_id and _CHAT_ID_OK.match(chat_id):
        return chat_id
    seed = chat_id or next((_text(m.get("content")) for m in messages if m.get("role") == "user"), "") or "chat"
    return "t-" + hashlib.sha256(seed.encode()).hexdigest()[:20]


def split_at(messages: list[dict], message_id: str) -> tuple[list[dict], dict | None]:
    """The conversation before the reviewed answer, and the answer (by id; else the last answer)."""
    index = next((i for i, m in enumerate(messages) if m.get("id") == message_id), None)
    if index is None:
        index = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=None)
    if index is None:
        return messages, None
    return messages[:index], messages[index]


def history(messages: list[dict]) -> list[dict]:
    """User and assistant text only, reasoning blocks dropped (what the pipe sends, too)."""
    out = []
    for m in messages:
        if m.get("role") not in ("user", "assistant"):
            continue
        text = _DETAILS.sub("", _text(m.get("content"))).strip()
        if text:
            out.append({"role": m["role"], "content": text})
    return out


class Action:
    """Approve a draft answer, or ask for a local one instead."""

    class Valves(BaseModel):
        """Settings an Open WebUI admin edits: the portal's address, its service key and the time limit."""

        SERVICE_URL: str = Field(default="http://127.0.0.1:8080", description="The portal's service API.")
        SERVICE_KEY: str = Field(default="", description="SH_PORTAL_SERVICE_KEY from the Secure Hermes .env.")
        TIMEOUT_S: int = Field(default=600, description="Longest a local answer may take, in seconds.")

    actions = [
        {"id": "approve", "name": "Approve answer", "icon_url": CHECK_ICON},
        {"id": "local", "name": "Ask for a local answer (nothing to the cloud)", "icon_url": SHIELD_ICON},
    ]

    def __init__(self):
        self.valves = self.Valves()
        self._client = lambda timeout: httpx.AsyncClient(timeout=timeout)  # tests replace it

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.valves.SERVICE_KEY}"}

    async def _emit(self, emitter, event: dict) -> None:
        if emitter is not None:
            try:
                await emitter(event)
            except Exception:  # noqa: BLE001 - a closed socket must not break the action
                pass

    async def _notify(self, emitter, kind: str, text: str) -> None:
        await self._emit(emitter, {"type": "notification", "data": {"type": kind, "content": text}})

    async def _status(self, emitter, text: str, done: bool) -> None:
        await self._emit(emitter, {"type": "status", "data": {"description": text, "done": done}})

    async def _portal_ok(self, http: httpx.AsyncClient) -> bool:
        """The portal proves it holds the service key before the key or any text is sent."""
        nonce = secrets.token_hex(16)
        try:
            r = await http.get(f"{self.valves.SERVICE_URL}/api/service/hello", params={"nonce": nonce})
            proof = str(r.json().get("proof") or "") if r.status_code == 200 else ""
        except (httpx.HTTPError, ValueError, AttributeError):
            return False
        want = hmac.new(
            self.valves.SERVICE_KEY.encode(), f"secure-hermes-portal:{nonce}".encode(), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(proof.encode("utf-8", "surrogatepass"), want.encode())

    async def action(self, body: dict, __user__: dict | None = None, __event_emitter__=None, __id__=None, **_):
        """Run the button the user pressed ("approve" or "local") on the answer ``body["id"]``."""
        emitter = __event_emitter__
        if not self.valves.SERVICE_KEY:
            await self._notify(emitter, "error", "Review is not configured: set the SERVICE_KEY valve (`make up`).")
            return None
        messages = body.get("messages") or []
        message_id = str(body.get("id") or "")
        before, answer = split_at(messages, message_id)
        if answer is None:
            await self._notify(emitter, "warning", "There is no answer to review here.")
            return None
        scope = {
            "user": user_id_for(str((__user__ or {}).get("id") or "anonymous")),
            "conversation": conversation_id(body.get("chat_id"), messages),
            "message": str(answer.get("id") or message_id),
        }
        async with self._client(httpx.Timeout(float(self.valves.TIMEOUT_S), connect=5.0)) as http:
            if not await self._portal_ok(http):
                await self._notify(emitter, "error", "Secure Hermes is not reachable; nothing was recorded or sent.")
                return None
            if __id__ == "local":
                return await self._local(http, emitter, scope, before, answer)
            return await self._approve(http, emitter, scope, answer)

    async def _review(self, http, scope: dict, verdict: str, digest: str | None, requests=None) -> tuple[int, str]:
        payload = {**scope, "verdict": verdict, "answer_sha256": digest}
        if requests is not None:
            payload["requests"] = requests
        try:
            r = await http.post(f"{self.valves.SERVICE_URL}/api/review", json=payload, headers=self._headers())
        except httpx.HTTPError:
            return 0, ""
        try:
            return r.status_code, str((r.json() or {}).get("verdict") or "")
        except ValueError:
            return r.status_code, ""

    async def _approve(self, http, emitter, scope: dict, answer: dict):
        status, verdict = await self._review(http, scope, "approved", answer_digest(_text(answer.get("content"))))
        if status == 404:
            await self._notify(
                emitter, "warning", "This answer has no draft record (it predates review), so nothing was recorded."
            )
            return None
        if status != 200:
            await self._notify(emitter, "error", "The approval could not be recorded; try again.")
            return None
        label = "Approved with your edits" if verdict == "edited" else "Approved"
        await self._status(emitter, f"✓ {label} (recorded in the audit log)", done=True)
        await self._notify(emitter, "success", f"{label}: recorded in the audit log.")
        return {"verdict": verdict}

    async def _local(self, http, emitter, scope: dict, before: list[dict], answer: dict):
        """Ask the question again with Sovereign on, and add the local answer under the draft."""
        turn = history(before)
        if not turn or turn[-1]["role"] != "user":
            await self._notify(emitter, "warning", "There is no question before this answer to ask again.")
            return None
        status, _ = await self._review(http, scope, "local_requested", None)
        if status not in (200, 404):
            await self._notify(emitter, "error", "The request could not be recorded; nothing was sent.")
            return None
        await self._status(emitter, "Answering on this device only (Sovereign)…", done=False)
        payload = {
            "messages": turn[-60:],
            "mode": "chat",
            "sovereign": True,
            "user": scope["user"],
            "conversation": scope["conversation"],
            "inline": True,
        }
        text, requests, error = await self._ask(http, payload)
        if error or not text.strip():
            await self._status(emitter, "The local answer failed", done=True)
            await self._notify(emitter, "error", error or "The local lane gave no answer.")
            return None
        addition = f"\n\n---\n\n**Local answer** (Sovereign: made without the cloud model)\n\n{text.strip()}\n"
        await self._emit(emitter, {"type": "message", "data": {"content": addition}})
        if requests:  # the answer now holds both: record it as the new draft
            combined = _text(answer.get("content")) + addition
            await self._review(http, scope, "draft", answer_digest(combined), requests[-64:])
        await self._status(emitter, "🛡️ Local answer added below; approve it with ✓ when you are satisfied", done=True)
        return {"verdict": "local_requested"}

    async def _ask(self, http, payload: dict) -> tuple[str, list[str], str]:
        """The portal's chat stream, read to the end: the answer text, its request ids, an error."""
        parts: list[str] = []
        requests: list[str] = []
        try:
            async with http.stream(
                "POST", f"{self.valves.SERVICE_URL}/api/chat", json=payload, headers=self._headers()
            ) as r:
                if r.status_code != 200:
                    return "", [], f"Secure Hermes refused the request (HTTP {r.status_code})."
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        event = json.loads(data)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if "delta" in event:
                        parts.append(str(event["delta"]))
                    elif "error" in event:
                        return "", [], str(event["error"])
                    elif "receipts" in event:
                        requests = [str(x["request_id"]) for x in event["receipts"] or [] if x.get("request_id")]
        except httpx.HTTPError as exc:
            return "", [], f"Secure Hermes is not reachable ({type(exc).__name__})."
        return "".join(parts), requests, ""
