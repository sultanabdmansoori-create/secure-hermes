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
import os
import threading
import time
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .levels import Level
from .textnorm import norm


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
    session_id: str
    _key: bytes = field(repr=False)
    _mac_key: bytes = field(repr=False)
    created_at: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)
    max_level: Level = Level.OPEN  # session levels only ever rise
    _by_token: dict[str, _Entry] = field(default_factory=dict, repr=False)
    _by_mac: dict[bytes, str] = field(default_factory=dict, repr=False)
    _counters: dict[str, int] = field(default_factory=dict, repr=False)
    # token of a value the gateway computed from a <calc:> formula -> that formula (tokens only)
    _derived: dict[str, str] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def new(cls, session_id: str) -> "SessionVault":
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
        return self._derived.get(token)

    def type_of(self, token: str) -> str | None:
        entry = self._by_token.get(token)
        return entry.span_type if entry else None

    def tokens(self) -> list[str]:
        return list(self._by_token)

    def items(self) -> list[tuple[str, str, str]]:
        """Decrypted ``(token, type, original)`` triples. Callers must keep these local."""
        return [(t, e.span_type, self.reveal(t) or "") for t, e in list(self._by_token.items())]

    def raise_level(self, level: Level) -> Level:
        with self._lock:
            self.max_level = max(self.max_level, level)
            return self.max_level

    def __len__(self) -> int:
        return len(self._by_token)


class VaultStore:
    """All live session vaults, purged after the retention TTL (NFR7: 24 h)."""

    def __init__(self, ttl_s: int = 86_400):
        self.ttl_s = ttl_s
        self._sessions: dict[str, SessionVault] = {}
        self._lock = threading.Lock()

    def get(self, session_id: str) -> SessionVault | None:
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
        with self._lock:
            self._sessions.pop(session_id, None)

    def purge_expired(self, now: float | None = None) -> int:
        now = now or time.time()
        with self._lock:
            expired = [sid for sid, v in self._sessions.items() if now - v.created_at > self.ttl_s]
            for sid in expired:
                del self._sessions[sid]
        return len(expired)

    def __len__(self) -> int:
        return len(self._sessions)
