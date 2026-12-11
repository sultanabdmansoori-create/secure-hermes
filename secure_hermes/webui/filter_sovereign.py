"""
title: Sovereign
id: secure_hermes_sovereign
author: Secure Hermes
version: 1.0.0
license: MIT
description: Sovereign mode for Secure Hermes. When on, the turn is answered by the model on this device and nothing leaves this machine; without that model the turn is refused, never sent to the cloud lane.
"""

# An Open WebUI toggle filter (ADR-32): the shield button in the message box. Open WebUI runs its
# inlet only when the user has switched it on for the chat; the Secure Hermes pipe then sends the
# turn with the Sovereign marker, which the gateway honours (a marker can only make a turn more
# private: device-only, or refused, ADR-41). `make up` installs this file and attaches it to the Secure Hermes models.

from __future__ import annotations

from pydantic import BaseModel, Field

SHIELD_ICON = (
    "data:image/svg+xml;base64,"
    "PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSJj"
    "dXJyZW50Q29sb3IiIHN0cm9rZS13aWR0aD0iMS44IiBzdHJva2UtbGluZWNhcD0icm91bmQiIHN0cm9rZS1saW5lam9pbj0icm91bmQiPjxw"
    "YXRoIGQ9Ik0xMiAzbDcgM3Y1YzAgNC41LTMgOC4zLTcgMTAtNC0xLjctNy01LjUtNy0xMFY2eiIvPjxwYXRoIGQ9Ik05IDEybDIgMiA0LTQi"
    "Lz48L3N2Zz4="
)


class Filter:
    """The Sovereign switch."""

    class Valves(BaseModel):
        """Settings an Open WebUI admin edits: this filter's order among filters."""

        priority: int = Field(default=0, description="Order among filters (lower runs first).")

    def __init__(self):
        self.valves = self.Valves()
        self.toggle = True  # shown as a switch in the message box
        self.icon = SHIELD_ICON

    async def inlet(self, body: dict, __event_emitter__=None) -> dict:
        """Mark the turn Sovereign; the pipe reads the mark and keeps the turn local."""
        metadata = body.setdefault("metadata", {}) if isinstance(body.get("metadata"), dict | None) else {}
        if isinstance(metadata, dict):
            metadata["sh_sovereign"] = True
        if __event_emitter__ is not None:
            try:
                await __event_emitter__(
                    {
                        "type": "status",
                        "data": {"description": "Sovereign: nothing goes to the cloud model", "done": False},
                    }
                )
            except Exception:  # noqa: BLE001 - status is cosmetic
                pass
        return body
