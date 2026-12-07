"""Deterministic policy engine (stand-in for the OPA sidecar; see ADR-9).

The policy sees metadata only (levels, span types, tool names, flags), never content. Models
may *propose* a level or spans; only this module and the gateway's state machine decide what
leaves the network.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .levels import Level


class Decision(str, Enum):  # noqa: UP042 - str() and f-strings keep the Enum form used in logs
    """What the gateway does with a turn (the ``decision`` field of sh.sanitize/1)."""

    GUARDED_EGRESS = "GUARDED_EGRESS"  # Open: no masking, egress guard still runs
    MASKED_EGRESS = "MASKED_EGRESS"  # Confidential+: masked payload to the cloud model
    LOCAL_ONLY = "LOCAL_ONLY"  # answered by the local lane; nothing goes to the cloud model
    BLOCK = "BLOCK"


@dataclass(frozen=True)
class PolicyDoc:
    """One version of config/policy.json, parsed: routing, floors, markings, tools, limits, kill switch."""

    version: str
    egress_enabled: bool
    confidence_threshold: float
    default_level: Level
    profiles: dict[Level, str]
    secret_approved_task_types: frozenset[str]
    rule_floors: dict[str, Level]
    label_markers: dict[Level, tuple[str, ...]]
    tools_max_level: dict[str, Level]
    max_tool_iterations: int
    max_input_tokens: int
    max_output_tokens: int
    visual_floors: dict[str, Level]
    msip_labels: dict[str, Level]
    attachments: dict
    workspace_tools: frozenset[str] = frozenset()  # their "path" must stay in the agent's workspace
    # The automatic kill switch: this many high-severity egress-guard hits within the window
    # (seconds) send every Confidential+ turn to the local lane until an operator resets it.
    kill_switch_hits: int = 2
    kill_switch_window_s: int = 3600
    # Admission control (architecture §G, ADR-34): chat and document requests in flight at once,
    # across all callers, and model calls per principal (client key, plus the signed-in user when
    # a front end names one) in any 60 s window. Over either limit: 429 with Retry-After.
    max_in_flight: int = 32
    per_principal_per_minute: int = 120
    # Seconds a request over the in-flight cap waits for a slot before 429 SH_BUSY (0: refuse at
    # once). A burst a little over the cap is then answered, not refused (adversarial test, 2026-12-07).
    busy_wait_s: float = 10.0

    @classmethod
    def from_json(cls, data: dict) -> PolicyDoc:
        """Build the document from parsed policy.json; raises KeyError or ValueError on a broken file."""
        admission = data.get("admission", {})
        if not isinstance(admission, dict):
            raise ValueError("policy 'admission' must be an object")
        return cls(
            version=str(data["version"]),
            egress_enabled=bool(data["egress_enabled"]),
            confidence_threshold=float(data["confidence_threshold"]),
            default_level=Level.parse(data["default_level"]),
            profiles={Level.parse(k): v for k, v in data["profiles"].items()},
            secret_approved_task_types=frozenset(data.get("secret_approved_task_types", [])),
            rule_floors={k: Level.parse(v) for k, v in data.get("rule_floors", {}).items()},
            label_markers={Level.parse(k): tuple(v) for k, v in data.get("label_markers", {}).items()},
            tools_max_level={k: Level.parse(v) for k, v in data.get("tools_max_level", {}).items()},
            max_tool_iterations=int(data["max_tool_iterations"]),
            max_input_tokens=int(data["max_input_tokens"]),
            max_output_tokens=int(data["max_output_tokens"]),
            visual_floors={k: Level.parse(v) for k, v in data.get("visual_floors", {}).items()},
            msip_labels={
                k.lower(): Level.parse(v) for k, v in data.get("msip_labels", {}).items() if not k.startswith("_")
            },
            attachments=dict(data.get("attachments", {})),
            workspace_tools=frozenset(data.get("workspace_tools", [])),
            kill_switch_hits=int(data.get("kill_switch", {}).get("severe_hits", 2)),
            kill_switch_window_s=int(data.get("kill_switch", {}).get("window_s", 3600)),
            max_in_flight=_positive_int(admission.get("max_in_flight", 32), "admission.max_in_flight"),
            per_principal_per_minute=_positive_int(
                admission.get("per_principal_per_minute", 120), "admission.per_principal_per_minute"
            ),
            busy_wait_s=_wait_seconds(admission.get("busy_wait_s", 10), "admission.busy_wait_s"),
        )


def _positive_int(value, name: str) -> int:
    """A limit from the policy file: a whole number of at least 1 (JSON true is not a number)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"policy {name} must be a whole number of at least 1, not {value!r}")
    return value


def _wait_seconds(value, name: str) -> float:
    """A wait from the policy file: a number of seconds from 0 to 60."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 60:
        raise ValueError(f"policy {name} must be a number of seconds from 0 to 60, not {value!r}")
    return float(value)


class Policy:
    """Loads ``policy.json`` and reloads it when the file changes (kill switch within seconds)."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        self._mtime = -1.0
        self._doc: PolicyDoc | None = None
        self.current()  # fail fast on a broken policy at startup

    def current(self) -> PolicyDoc:
        """The policy document, re-read from disk when the file has changed."""
        mtime = self._path.stat().st_mtime
        with self._lock:
            if self._doc is None or mtime != self._mtime:
                doc = PolicyDoc.from_json(json.loads(self._path.read_text(encoding="utf-8")))
                self._doc, self._mtime = doc, mtime
            return self._doc

    # ----------------------------------------------------------------- decisions

    def decide(self, level: Level, *, task_type: str | None = None, has_images: bool = False) -> Decision:
        """Route a turn by its final level (ADR-5 graded profiles)."""
        doc = self.current()
        if has_images:
            # Pixels never leave. With the document service on (the default), images are read into
            # text before this point (ADR-17); an image reaches here only without it, and the turn
            # is then answered locally.
            return Decision.LOCAL_ONLY
        if level == Level.OPEN:
            return Decision.GUARDED_EGRESS if doc.egress_enabled else Decision.LOCAL_ONLY
        if not doc.egress_enabled:
            return Decision.LOCAL_ONLY  # kill switch: every Confidential+ turn stays local
        if level == Level.SECRET and (task_type is None or task_type not in doc.secret_approved_task_types):
            return Decision.LOCAL_ONLY
        return Decision.MASKED_EGRESS

    def profile(self, level: Level) -> str:
        """Masking profile for a level (none, standard or strict; strict when unlisted)."""
        return self.current().profiles.get(level, "strict")

    def floor_for_span_type(self, span_type: str) -> Level:
        """Minimum level a span type found by the rules sets for the turn (Open when it sets none)."""
        return self.current().rule_floors.get(span_type, Level.OPEN)

    def allow_tool(self, tool_name: str, level: Level) -> bool:
        """A cloud-proposed tool call runs only if policy allows that tool at this level."""
        max_allowed = self.current().tools_max_level.get(tool_name)
        return max_allowed is not None and level <= max_allowed

    def label_level(self, text: str) -> Level | None:
        """Deterministic label read from explicit markings in the text (ADR-3).

        Recognised forms, on their own line: ``CONFIDENTIAL``, ``Classification: SENSITIVE``,
        ``التصنيف: حساس`` and the document-service marker ``[[SH-LABEL:SECRET]]``. Prose that
        merely contains the word "secret" does not count. Labels can only raise a level.
        """
        found: Level | None = None
        doc = self.current()
        for level, markers in doc.label_markers.items():
            for marker in sorted(markers, key=len, reverse=True):
                m = re.escape(marker)
                pattern = (
                    rf"(?m)^\s*(?:\[\[SH-LABEL:\s*{m}\s*\]\]|(?:Classification|التصنيف)\s*:\s*{m}|{m})\s*$"
                    rf"|\[\[SH-LABEL:\s*{m}\s*\]\]"
                )
                if re.search(pattern, text):
                    found = level if found is None else max(found, level)
                    break
        return found
