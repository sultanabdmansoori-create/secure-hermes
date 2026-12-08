"""Admission control (architecture §G "≤ 32 in flight, 10/min/user, 429"; ADR-34).

Two limits, both read from ``config/policy.json`` (``admission``) on every request, so they
follow the policy's hot reload:

* **In flight.** At most ``max_in_flight`` chat and document requests are in progress at once,
  across every caller. A streamed answer counts until its stream ends, fails or the client
  disconnects. A request over the cap waits up to ``busy_wait_s`` (10 s) for a slot, doing no work
  meanwhile, then is refused with ``429 SH_BUSY``. The wait is short and bounded so that a burst a
  little over the cap is answered (the adversarial test's 40 sessions at once: 8 were refused when
  the refusal was immediate, because a real turn takes about 5 s and the client retried twice after
  1 s), while sustained overload is still refused rather than queued into timeouts.
* **Per principal.** At most ``per_principal_per_minute`` model calls in any 60 s window (a
  sliding window, not a fixed minute) per principal: the client key's owner id (``owner_of``)
  plus, when a multi-user front end names one, the signed-in user (``[[SH-USER:<id>]]``, ADR-32),
  so the users of one service key are limited separately. Over it: ``429 SH_RATE_LIMITED``.

Both refusals happen before any work (no audit record opened, no detection, nothing sent), carry
``retryable: true`` and a ``Retry-After`` header (the OpenAI SDK that Hermes uses waits that long
and retries), and are written to the audit chain as content-free ``admission.refused`` events.
A refused request does not use up the caller's budget.
"""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import NamedTuple

from .audit import AuditStore
from .gateway import GatewayError
from .metrics import Metrics
from .policy import Policy, PolicyDoc

WINDOW_S = 60.0
BUSY_RETRY_AFTER_S = 1  # a slot frees as soon as any answer ends
BUSY_POLL_S = 0.05  # how often a waiting request looks for a free slot


class AdmissionRefused(GatewayError):
    """A 429 from admission control; ``retry_after`` (whole seconds) goes in the Retry-After header."""

    def __init__(self, code: str, message: str, retry_after: int):
        super().__init__(429, code, message, type_="rate_limit_error", retryable=True)
        self.retry_after = retry_after


class Ticket:
    """One admitted request's in-flight slot. ``release()`` frees it exactly once."""

    __slots__ = ("_admission", "released")

    def __init__(self, admission: Admission):
        self._admission = admission
        self.released = False

    def release(self) -> bool:
        """Free the slot; True the first time, False after (safe to call from every exit path)."""
        return self._admission._release(self)


class _Refusal(NamedTuple):
    """Why ``Admission._try`` refused, in the order ``Admission._refuse`` takes it."""

    code: str
    retry_after: int
    principal: str
    in_flight: int
    doc: PolicyDoc


class Admission:
    """The in-flight cap and the per-principal sliding-window rate limit (see the module docstring)."""

    def __init__(
        self, policy: Policy, audit: AuditStore, metrics: Metrics, clock: Callable[[], float] = time.monotonic
    ):
        self._policy, self._audit, self._metrics, self._clock = policy, audit, metrics, clock
        self._lock = threading.Lock()
        self._in_flight = 0
        self._calls: dict[str, deque[float]] = {}  # principal -> admitted calls' times, oldest first
        self._swept = clock()

    @property
    def in_flight(self) -> int:
        """Requests admitted and not yet finished."""
        return self._in_flight

    def admit(self, route: str, owner: str, user: str | None = None) -> Ticket:
        """Take an in-flight slot and a unit of the principal's budget, or raise AdmissionRefused (429)."""
        result = self._try(owner, user)
        if isinstance(result, Ticket):
            return result
        raise self._refuse(*result, route)

    async def admit_waiting(self, route: str, owner: str, user: str | None = None) -> Ticket:
        """``admit``, except that a request over the in-flight cap waits up to the policy's
        ``busy_wait_s`` for a slot before its 429. A rate-limited request is refused at once."""
        start = time.monotonic()
        deadline = start + self._policy.current().busy_wait_s  # real time, whatever the clock
        while True:
            result = self._try(owner, user)
            if isinstance(result, Ticket):
                self._metrics.observe("sh_admission_wait_seconds", time.monotonic() - start, route=route)
                return result
            if result.code != "SH_BUSY" or time.monotonic() >= deadline:
                self._metrics.observe("sh_admission_wait_seconds", time.monotonic() - start, route=route)
                raise self._refuse(*result, route)
            await asyncio.sleep(BUSY_POLL_S)

    def _try(self, owner: str, user: str | None) -> Ticket | _Refusal:
        """A slot, or the refusal's details; records nothing for a refusal."""
        doc = self._policy.current()
        principal = f"{owner}/{user}" if user else owner
        now = self._clock()
        with self._lock:
            self._sweep(now)
            calls = self._calls.setdefault(principal, deque())
            while calls and calls[0] <= now - WINDOW_S:
                calls.popleft()
            if len(calls) >= doc.per_principal_per_minute:
                # The window frees a place when enough of its oldest calls have aged out (more than
                # one when a policy reload lowered the limit below what is already in the window).
                wait = calls[len(calls) - doc.per_principal_per_minute] + WINDOW_S - now
                refusal = ("SH_RATE_LIMITED", wait)
            elif self._in_flight >= doc.max_in_flight:
                refusal = ("SH_BUSY", BUSY_RETRY_AFTER_S)
            else:
                calls.append(now)
                self._in_flight += 1
                self._metrics.set("sh_in_flight", self._in_flight)
                return Ticket(self)
            in_flight = self._in_flight
        code, wait = refusal
        return _Refusal(code, max(1, math.ceil(wait)), principal, in_flight, doc)

    def _release(self, ticket: Ticket) -> bool:
        with self._lock:
            if ticket.released:
                return False
            ticket.released = True
            self._in_flight -= 1
            self._metrics.set("sh_in_flight", self._in_flight)
            return True

    def _sweep(self, now: float) -> None:
        """Forget principals with no call in the window (at most once a window); caller holds the lock."""
        if now - self._swept < WINDOW_S:
            return
        self._swept = now
        for principal in [p for p, calls in self._calls.items() if not calls or calls[-1] <= now - WINDOW_S]:
            del self._calls[principal]

    def _refuse(
        self, code: str, retry_after: int, principal: str, in_flight: int, doc: PolicyDoc, route: str
    ) -> AdmissionRefused:
        self._metrics.inc("sh_admission_refusals_total", code=code, route=route)
        self._audit.event(
            "admission",
            "admission.refused",
            None,
            {
                "code": code,
                "route": route,
                "principal": principal,  # key fingerprint and pseudonymous user id, never a key
                "in_flight": in_flight,
                "max_in_flight": doc.max_in_flight,
                "per_principal_per_minute": doc.per_principal_per_minute,
                "retry_after_s": retry_after,
            },
        )
        if code == "SH_BUSY":
            message = (
                f"The gateway is answering its limit of {doc.max_in_flight} requests at once. "
                f"Nothing was sent outside. Retry in {retry_after} s."
            )
        else:
            message = (
                f"This user has made {doc.per_principal_per_minute} model calls in the last minute, the "
                f"limit per user. Nothing was sent outside. Retry in {retry_after} s."
            )
        return AdmissionRefused(code, message, retry_after)
