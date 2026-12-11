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
import hmac
import re
import secrets

CONVERSATION_MARKER = "[[SH-CONV:{}]]"
CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_MARKER_RE = re.compile(r"\[\[SH-CONV:([A-Za-z0-9-]{1,64})\]\]\n?")

# Multi-user front ends (Open WebUI, ADR-32) name the signed-in user with a second marker. The
# gateway then confines that turn's file tools to the user's own workspace folder,
# ``users/<id>/`` (see gateway._outside_workspace), so one user's agent cannot read, list or
# overwrite another user's files through the shared Hermes runtime.
USER_MARKER = "[[SH-USER:{}]]"
USER_ID_RE = re.compile(r"^[a-z0-9]{6,32}$")
_USER_MARKER_RE = re.compile(r"\[\[SH-USER:([a-z0-9]{6,32})\]\]\n?")


def user_folder(user_id: str) -> str:
    """The workspace folder of a signed-in user, relative to the agent's workspace."""
    if not USER_ID_RE.match(user_id):
        raise ValueError("invalid user id")
    return f"users/{user_id}"


def user_id_for(external_id: str) -> str:
    """A front end's own user id (any string) as a short, path-safe id: 16 hex characters."""
    return "u" + _digest(f"user:{external_id}", 15)


def _digest(text: str, n: int = 12) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def owner_of(key: str) -> str:
    """A short, stable fingerprint of a client key (never the key itself)."""
    return "k" + _digest(key, 10)


def same_key(given: str, expected: str) -> bool:
    """Whether two keys are equal, compared in constant time.

    Both are compared as bytes: ``hmac.compare_digest`` raises TypeError for text that is not
    ASCII, and a header value can hold any byte (the server decodes it as Latin-1)."""
    return hmac.compare_digest(given.encode("utf-8", "surrogatepass"), expected.encode("utf-8", "surrogatepass"))


def scoped(owner: str, session_id: str) -> str:
    """The gateway's internal id for a client's session: ``<owner>:<session>``."""
    return f"{owner}:{session_id}"


def unscoped(owner: str, internal_id: str) -> str:
    """The id as the client named it (inverse of :func:`scoped`)."""
    prefix = owner + ":"
    return internal_id[len(prefix) :] if internal_id.startswith(prefix) else internal_id


def _text(content) -> str:
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content if isinstance(content, str) else ""


def _take_marker(messages, pattern: re.Pattern, prefix: str) -> str | None:
    """Remove a marker from the system messages, in place; return its id, if any.

    Only system and developer messages are read: a user (or a document, or a tool result) that
    writes a marker into the conversation cannot choose a session or a workspace folder.
    """
    found = None
    for m in messages if isinstance(messages, list) else []:
        if not isinstance(m, dict) or m.get("role") not in ("system", "developer"):
            continue
        content = m.get("content")
        if isinstance(content, str) and prefix in content:
            match = pattern.search(content)
            if match:
                found = found or match.group(1)
                m["content"] = pattern.sub("", content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str) and prefix in part["text"]:
                    match = pattern.search(part["text"])
                    if match:
                        found = found or match.group(1)
                        part["text"] = pattern.sub("", part["text"])
    return found


def take_conversation_marker(messages) -> str | None:
    """Remove ``[[SH-CONV:<id>]]`` from the system messages, in place; return the id, if any."""
    return _take_marker(messages, _MARKER_RE, "[[SH-CONV:")


def take_user_marker(messages) -> str | None:
    """Remove ``[[SH-USER:<id>]]`` from the system messages, in place; return the id, if any."""
    return _take_marker(messages, _USER_MARKER_RE, "[[SH-USER:")


def conversation_session(runtime_session: str, messages, conversation: str | None = None) -> str:
    """Per-conversation session id under a runtime-level id (see the module docstring)."""
    if conversation:
        return f"{runtime_session}.c{_digest(conversation)}"
    first = next((m.get("content") for m in messages or [] if isinstance(m, dict) and m.get("role") == "user"), None)
    if first is None:
        return f"{runtime_session}.a{secrets.token_hex(6)}"
    return f"{runtime_session}.{_digest(_text(first))}"
