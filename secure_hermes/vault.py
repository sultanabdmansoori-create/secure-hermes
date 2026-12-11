"""Session vault: typed token -> original value, encrypted at rest in memory.

Each session gets its own AES-256-GCM key. Every value is sealed with a fresh nonce and the
session id as associated data, so a ciphertext (or token) copied into another session cannot be
opened there. Lookups by value use an HMAC of the normalised value, so the vault never holds a
plaintext index. Tokens are deterministic per session (same value -> same token), which keeps
re-masked history byte-identical across turns and retries.

The architecture keeps this in Valkey with keys wrapped by OpenBao (ADR-8 records the change to
an in-process store for this deliverable). ``VaultStore`` is the seam where that swap happens.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import ClassVar

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .levels import Level
from .textnorm import fold_ci, norm


class VaultError(RuntimeError):
    """The vault could not store a value. The turn must not reach egress."""


@dataclass
class _Entry:
    token: str
    span_type: str
    nonce: bytes
    ciphertext: bytes


@dataclass
class SessionVault:
    """One session's vault: token -> sealed original, looked up by token or by an HMAC of the value.

    It also carries the session state that must outlive a turn: its highest level (which only
    rises), the formulas behind locally computed values, and what the cloud model wrote itself.
    """

    session_id: str
    _key: bytes = field(repr=False)
    _mac_key: bytes = field(repr=False)
    created_at: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)
    max_level: Level = Level.OPEN  # session levels only ever rise
    # Set when a turn could not be classified (classifier down or refused, sanitize timeout): its
    # content's level is unknown, so the next turn is classified on the whole conversation, not
    # only its new messages (ADR-27). Cleared by a successful classification.
    classify_all_next: bool = False
    # The session is Secret only because the classifier was unsure of a lower level: no label,
    # rule or confident classification said Secret. While this holds, its turns are local as a
    # precaution and are kept off an answer model at the cloud provider (ADR-41). Cleared when a
    # label, a rule or the classifier itself rates a turn Secret.
    secret_in_doubt: bool = False
    _by_token: dict[str, _Entry] = field(default_factory=dict, repr=False)
    _by_mac: dict[bytes, str] = field(default_factory=dict, repr=False)
    _counters: dict[str, int] = field(default_factory=dict, repr=False)
    # token of a value the gateway computed from a <calc:> formula -> that formula (tokens only)
    _derived: dict[str, str] = field(default_factory=dict, repr=False)
    # What the cloud model itself wrote in this session, masked, as it wrote it (ADR-23). Holds
    # tokens and the model's own words, never an original value.
    _authored: list[str] = field(default_factory=list, repr=False)
    _authored_chars: int = 0
    # Lines the gateway restored from the model's output -> the masked line the model wrote,
    # sealed like every value (the restored line holds originals). Keyed by an HMAC (ADR-23).
    _echo: dict[bytes, tuple[int, bytes, bytes]] = field(default_factory=dict, repr=False)
    # Identifying tokens whose value reached a signed-in user's session only through the system
    # prompt, e.g. the server account's name in Hermes's home-directory line. The user is shown
    # them as [withheld]: typing "[PERSON_1]" must not reveal a value the user never supplied
    # (scenario test, ADR-32). Set by the gateway on each scoped turn.
    system_only: frozenset[str] = frozenset()
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    AUTHORED_CAP: ClassVar[int] = 400_000  # characters of the model's own output kept per session
    ECHO_CAP: ClassVar[int] = 2_000  # restored lines remembered per session
    ECHO_MIN: ClassVar[int] = 6  # shorter restored lines are not worth matching

    @classmethod
    def new(cls, session_id: str) -> SessionVault:
        """An empty vault for ``session_id`` with a fresh AES-256-GCM key and HMAC key."""
        return cls(session_id=session_id, _key=AESGCM.generate_key(bit_length=256), _mac_key=os.urandom(32))

    def _mac(self, span_type: str, value: str) -> bytes:
        return hmac.new(self._mac_key, f"{span_type}\x00{norm(value)}".encode(), hashlib.sha256).digest()

    def token_for(self, span_type: str, original: str) -> str:
        """Return the session token for this value, creating it on first sight."""
        mac = self._mac(span_type, original)
        with self._lock:
            self.last_used = time.time()
            existing = self._by_mac.get(mac)
            if existing is not None:
                return existing
            n = self._counters.get(span_type, 0) + 1
            token = f"[{span_type}_{n}]"
            nonce = os.urandom(12)
            try:
                ct = AESGCM(self._key).encrypt(nonce, original.encode("utf-8"), self.session_id.encode())
            except Exception as exc:  # pragma: no cover - defensive
                raise VaultError(f"vault write failed: {exc}") from exc
            self._counters[span_type] = n
            self._by_token[token] = _Entry(token, span_type, nonce, ct)
            self._by_mac[mac] = token
            return token

    def reveal(self, token: str) -> str | None:
        """Original value for a token from *this* session, or None (unknown or foreign)."""
        entry = self._by_token.get(token)
        if entry is None:
            return None
        self.last_used = time.time()
        return AESGCM(self._key).decrypt(entry.nonce, entry.ciphertext, self.session_id.encode()).decode("utf-8")

    def note_derived(self, value: str, formula: str) -> str:
        """Record that ``value`` was computed locally from ``formula`` (which holds only tokens).

        When the model's own earlier turn comes back in the history, the value is shown to it as
        the formula it wrote, not as a new token it has never seen (see SanitizeResult.outbound_messages).
        """
        token = self.token_for("AMOUNT", value)
        with self._lock:
            self._derived.setdefault(token, formula)
        return token

    def derived_formula(self, token: str) -> str | None:
        """The ``<calc:>`` formula a token's value was computed from, or None if it was not computed."""
        return self._derived.get(token)

    def note_echo(self, restored: str, masked: str) -> None:
        """Remember that the gateway turned the model's ``masked`` text into ``restored``.

        When that restored text comes back (the model's own tool call in the history, a file it
        wrote read back, a diff of it), the sanitizer puts the model's own text back instead of
        detecting again. Re-detection is lossy: in a CSV the restored "AED 2,795,000" next to a
        "100" column read as one amount "AED 2,795,000,100", a token the model had never written,
        and it patched that line until the tool limit (stress test, 2026-11-09). Pairs are kept
        per line, so a line of the file found inside a tool result is matched too.
        """
        if restored == masked:
            return
        r_lines, m_lines = restored.split("\n"), masked.split("\n")
        pairs = list(zip(r_lines, m_lines, strict=True)) if len(r_lines) == len(m_lines) else [(restored, masked)]
        for r, m in pairs:
            if r == m or len(r.strip()) < self.ECHO_MIN:
                continue
            mac = hmac.new(self._mac_key, b"echo\x00" + r.encode("utf-8"), hashlib.sha256).digest()
            nonce = os.urandom(12)
            plain = json.dumps([r, m], ensure_ascii=False).encode()
            ct = AESGCM(self._key).encrypt(nonce, plain, self.session_id.encode())
            with self._lock:
                self._echo[mac] = (len(r), nonce, ct)
                while len(self._echo) > self.ECHO_CAP:
                    self._echo.pop(next(iter(self._echo)))

    def echoes(self) -> list[tuple[str, str]]:
        """``(restored, masked)`` pairs, longest restored text first. Callers must keep these local."""
        with self._lock:
            sealed = sorted(self._echo.values(), key=lambda e: -e[0])
        return [tuple(json.loads(AESGCM(self._key).decrypt(n, ct, self.session_id.encode()))) for _, n, ct in sealed]

    def note_authored(self, masked_text: str) -> None:
        """Record text the cloud model produced (before restoration: tokens, not originals)."""
        if not masked_text or not masked_text.strip():
            return
        folded = fold_ci(masked_text)
        with self._lock:
            self._authored.append(folded)
            self._authored_chars += len(folded)
            while self._authored_chars > self.AUTHORED_CAP and len(self._authored) > 1:
                self._authored_chars -= len(self._authored.pop(0))

    def authored(self, value: str) -> bool:
        """True if the cloud model itself wrote ``value`` (as a whole word or phrase) this session.

        Such a value is already known to the cloud model, so masking it again protects nothing; it
        only shows the model its own words replaced by tokens it never wrote, which made GPT-6.1
        rewrite the same file until the tool limit stopped it (portal, 2026-11-09). Only spans
        proposed by statistical detectors are exempted this way; vault values, rules and
        dictionaries are always masked (see Sanitizer.sanitize).
        """
        needle = fold_ci(value.strip())
        if len(needle) < 3 or not self._authored:
            return False
        pattern = re.compile(rf"(?<!\w){re.escape(needle)}(?!\w)")
        with self._lock:
            corpus = list(self._authored)
        return any(pattern.search(text) for text in corpus)

    def type_of(self, token: str) -> str | None:
        """Span type of a token from this session, or None if the token is unknown here."""
        entry = self._by_token.get(token)
        return entry.span_type if entry else None

    def tokens(self) -> list[str]:
        """Every token issued in this session, in the order they were issued."""
        return list(self._by_token)

    def items(self) -> list[tuple[str, str, str]]:
        """Decrypted ``(token, type, original)`` triples. Callers must keep these local."""
        return [(t, e.span_type, self.reveal(t) or "") for t, e in list(self._by_token.items())]

    def raise_level(self, level: Level) -> Level:
        """Raise the session's level to at least ``level`` (it never drops) and return the result."""
        with self._lock:
            self.max_level = max(self.max_level, level)
            return self.max_level

    def __len__(self) -> int:
        return len(self._by_token)

    def user_view(self) -> SessionVault:
        """The vault as its user may see it when restoring output: ``system_only`` tokens reveal nothing."""
        return _UserView(self) if self.system_only else self  # type: ignore[return-value]


class _UserView:
    """A vault whose ``reveal`` withholds the ``system_only`` tokens; everything else is the vault's."""

    def __init__(self, vault: SessionVault):
        self._vault = vault

    def reveal(self, token: str) -> str | None:
        """The token's original value, or None for a ``system_only`` token."""
        return None if token in self._vault.system_only else self._vault.reveal(token)

    def __getattr__(self, name: str):
        return getattr(self._vault, name)


class VaultStore:
    """All live session vaults, purged after the retention TTL (NFR7: 24 h)."""

    def __init__(self, ttl_s: int = 86_400):
        self.ttl_s = ttl_s
        self._sessions: dict[str, SessionVault] = {}
        self._lock = threading.Lock()

    def get(self, session_id: str) -> SessionVault | None:
        """The session's vault, or None; a vault created more than ``ttl_s`` ago is dropped first."""
        with self._lock:
            vault = self._sessions.get(session_id)
        if vault is not None and time.time() - vault.created_at > self.ttl_s:
            self.drop(session_id)
            return None
        return vault

    def get_or_create(self, session_id: str) -> tuple[SessionVault, bool]:
        """Return ``(vault, created)``."""
        vault = self.get(session_id)
        if vault is not None:
            return vault, False
        with self._lock:
            vault = self._sessions.get(session_id)
            if vault is None:
                vault = SessionVault.new(session_id)
                self._sessions[session_id] = vault
                return vault, True
            return vault, False

    def drop(self, session_id: str) -> None:
        """Remove a session's vault from the store; an unknown session is ignored."""
        with self._lock:
            self._sessions.pop(session_id, None)

    def purge_expired(self, now: float | None = None) -> int:
        """Drop every vault created more than ``ttl_s`` before ``now`` (default: now); return how many."""
        now = now or time.time()
        with self._lock:
            expired = [sid for sid, v in self._sessions.items() if now - v.created_at > self.ttl_s]
            for sid in expired:
                del self._sessions[sid]
        return len(expired)

    def __len__(self) -> int:
        return len(self._sessions)
