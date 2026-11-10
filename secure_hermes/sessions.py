"""Gateway session ids: whose session it is, and which conversation (ADR-13, ADR-26).

A session holds one vault (the token map) and one sensitivity level, so two rules keep sessions
apart:

* **Owner.** The id a client sends is scoped by the key it authenticated with (:func:`scoped`).
  Holding one runtime's key is then not enough to read another runtime's receipts or thinking,
  or to have the gateway restore another runtime's tokens by naming that runtime's session id.
* **Conversation.** Hermes v0.14 sends one runtime-level id (on its base URL) for every
  conversation it runs. The portal names each conversation with a marker in its system prompt,
  ``[[SH-CONV:<id>]]``, which the gateway takes out of the messages before anything else reads
  them (:func:`take_conversation_marker`). Other clients' conversations are told apart by a hash
  of their first user message, and a call with no user message (some of Hermes's auxiliary
  calls) gets a session of its own. A new session is always classified on its full content, so
  splitting sessions never lowers protection.
"""
from __future__ import annotations

import hashlib
import re
import secrets

CONVERSATION_MARKER = "[[SH-CONV:{}]]"
CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_MARKER_RE = re.compile(r"\[\[SH-CONV:([A-Za-z0-9-]{1,64})\]\]\n?")


def _digest(text: str, n: int = 12) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def owner_of(key: str) -> str:
    """A short, stable fingerprint of a client key (never the key itself)."""
    return "k" + _digest(key, 10)


def scoped(owner: str, session_id: str) -> str:
    """The gateway's internal id for a client's session: ``<owner>:<session>``."""
    return f"{owner}:{session_id}"


def unscoped(owner: str, internal_id: str) -> str:
    """The id as the client named it (inverse of :func:`scoped`)."""
    prefix = owner + ":"
    return internal_id[len(prefix):] if internal_id.startswith(prefix) else internal_id


def _text(content) -> str:
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content if isinstance(content, str) else ""


def take_conversation_marker(messages) -> str | None:
    """Remove ``[[SH-CONV:<id>]]`` from the system messages, in place; return the id, if any."""
    found = None
    for m in messages if isinstance(messages, list) else []:
        if not isinstance(m, dict) or m.get("role") not in ("system", "developer"):
            continue
        content = m.get("content")
        if isinstance(content, str) and "[[SH-CONV:" in content:
            match = _MARKER_RE.search(content)
            if match:
                found = found or match.group(1)
                m["content"] = _MARKER_RE.sub("", content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str) and "[[SH-CONV:" in part["text"]:
                    match = _MARKER_RE.search(part["text"])
                    if match:
                        found = found or match.group(1)
                        part["text"] = _MARKER_RE.sub("", part["text"])
    return found


def conversation_session(runtime_session: str, messages, conversation: str | None = None) -> str:
    """Per-conversation session id under a runtime-level id (see the module docstring)."""
    if conversation:
        return f"{runtime_session}.c{_digest(conversation)}"
    first = next((m.get("content") for m in messages or [] if isinstance(m, dict) and m.get("role") == "user"),
                 None)
    if first is None:
        return f"{runtime_session}.a{secrets.token_hex(6)}"
    return f"{runtime_session}.{_digest(_text(first))}"
