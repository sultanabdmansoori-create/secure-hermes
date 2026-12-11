"""Offline mode (``SH_OFFLINE=1``): SIMULATED stand-ins for the two external model services.

Without Core42 and Azure Foundry keys the gateway cannot classify or answer. This mode replaces
the two clients with deterministic simulations so the rest of the system (portal, Hermes Agent,
detection with rules, dictionaries and GLiNER, levels and policy, masking, the egress guard,
the vault, restoration, receipts and the audit chain) runs and can be inspected end to end on any
machine. Nothing here is a model, and every answer says so:

* ``OfflineLocal`` stands in for Core42 (classifier and local lane). Its level is Confidential
  when the deterministic detectors found something to mask and Open otherwise, so markings and
  rule floors decide as usual; it proposes no extra spans. Its "answer" is a fixed note.
* ``OfflineCloud`` stands in for Azure Foundry (cloud lane). It never calls a tool. Its answer
  lists the placeholders it received, which the gateway then restores: the portal shows the
  real values in the answer and the masked text in the receipt, which is the round trip the
  real system performs.

The evaluations, the live tests and every number in docs/EVALUATION.md use the real services,
never this mode.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

from .config import CloudModel
from .egress import Event, Finished, RouteSelected, TextDelta
from .levels import Level
from .local_model import Assessment
from .textnorm import estimate_tokens

OFFLINE_MODEL = CloudModel("offline-simulated", "offline-simulated", "chat", None, 0.0, 0.0)
_TOKEN = re.compile(r"\[(?:PERSON|ORG|LOC|CODENAME|ID|IBAN|TRN|CONTACT|AMOUNT|DATE|ENCODED)_\d{1,4}\]")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return ""


def _last_user(messages: list[dict]) -> str:
    return next((_text(m.get("content")) for m in reversed(messages) if m.get("role") == "user"), "")


class OfflineLocal:
    """Simulated local model (Core42's place). Deterministic; never contacts anything."""

    answer_provider = "offline"
    answers_at_cloud_provider = False

    async def assess(self, text: str, already_masked: list[str]) -> Assessment:
        """Confidential when the deterministic detectors found something, else Open; no extra spans."""
        level = Level.CONFIDENTIAL if already_masked else Level.OPEN
        return Assessment(level, 0.95, [], 0.0, None)

    async def reidentify(self, masked_text: str, tokens: list[str]) -> dict[str, str]:
        """Simulated residual-risk check: the simulation names nothing."""
        return {}

    async def answer(self, messages: list[dict], tools, max_tokens: int, timeout_s: float = 45.0) -> dict:
        """A fixed note in place of a local answer; never calls a tool."""
        question = _last_user(messages)
        content = (
            "Simulated local answer (offline mode: no model was called). This turn stayed on the local "
            "lane, where the on-premises model answers in production; nothing was sent to the cloud lane. "
            f"Your message had {len(question):,} characters."
        )
        return {
            "message": {"role": "assistant", "content": content},
            "finish_reason": "stop",
            "usage": {"prompt_tokens": estimate_tokens(question), "completion_tokens": estimate_tokens(content)},
            "model": "offline-simulated",
        }

    async def complete(self, deployment: str, body: dict, timeout_s: float) -> dict:
        """Image reading has no offline simulation: the reader falls back to local OCR."""
        raise RuntimeError("offline mode: no local vision model")

    async def health(self) -> bool:
        """Always ready: nothing to reach."""
        return True

    async def aclose(self) -> None:
        """Nothing to close."""
        return None


class OfflineCloud:
    """Simulated cloud model (Azure Foundry's place). Answers with the placeholders it received."""

    models = (OFFLINE_MODEL,)

    async def stream(self, messages: list[dict], tools, max_tokens: int, tool_choice=None) -> AsyncIterator[Event]:
        """Stream a fixed answer that lists the placeholders in the last user message."""
        question = _last_user(messages)
        tokens = list(dict.fromkeys(_TOKEN.findall(question)))
        if tokens:
            listed = "\n".join(f"- {t}" for t in tokens)
            body = (
                "Simulated cloud answer (offline mode: no model was called). The values you wrote reached "
                f"me only as placeholders; the gateway restored them for you here:\n{listed}\n\n"
                "The privacy receipt shows the masked text that left."
            )
        else:
            body = (
                "Simulated cloud answer (offline mode: no model was called). Nothing in your message needed "
                "masking, so it would have gone to the cloud model as written."
            )
        yield RouteSelected(OFFLINE_MODEL, 1)
        for i in range(0, len(body), 40):
            yield TextDelta(body[i : i + 40])
        yield Finished("stop", estimate_tokens(question), estimate_tokens(body))

    async def aclose(self) -> None:
        """Nothing to close."""
        return None
