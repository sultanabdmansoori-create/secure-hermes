"""Deterministic policy engine (stand-in for the OPA sidecar; see ADR-9).

The policy sees metadata only (levels, span types, tool names, flags), never content. Models
may *propose* a level or spans; only this module and the gateway's state machine decide what
leaves the network.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from .levels import Level

log = logging.getLogger(__name__)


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
    # The Secret residual-risk gate (ADR-37): the largest share of a Secret turn's tokens the local
    # model may re-identify before the turn stays local. 0: any re-identified value keeps it local.
    secret_residual_risk_max: float = 0.0

    @classmethod
    def from_json(cls, data: dict) -> PolicyDoc:
        """Build the document from parsed policy.json; raises KeyError or ValueError on a broken file."""
        admission = data.get("admission", {})
        kill_switch = data.get("kill_switch", {})
        if not isinstance(admission, dict) or not isinstance(kill_switch, dict):
            raise ValueError("policy 'admission' and 'kill_switch' must be objects")
        levels = {
            name: {k: Level.parse(v) for k, v in _table(data.get(name, {}), name).items() if not k.startswith("_")}
            for name in ("rule_floors", "tools_max_level", "visual_floors", "msip_labels")
        }
        return cls(
            version=str(data["version"]),
            # Strict types: bool("false") is True, which would leave the manual kill switch on.
            egress_enabled=_flag(data["egress_enabled"], "egress_enabled"),
            confidence_threshold=_share(data["confidence_threshold"], "confidence_threshold"),
            default_level=Level.parse(data["default_level"]),
            profiles={Level.parse(k): _text(v, "profiles") for k, v in _table(data["profiles"], "profiles").items()},
            secret_approved_task_types=frozenset(
                _names(data.get("secret_approved_task_types", []), "secret_approved_task_types")
            ),
            rule_floors=levels["rule_floors"],
            label_markers={
                Level.parse(k): tuple(_names(v, "label_markers"))
                for k, v in _table(data.get("label_markers", {}), "label_markers").items()
            },
            tools_max_level=levels["tools_max_level"],
            max_tool_iterations=_positive_int(data["max_tool_iterations"], "max_tool_iterations"),
            max_input_tokens=_positive_int(data["max_input_tokens"], "max_input_tokens"),
            max_output_tokens=_positive_int(data["max_output_tokens"], "max_output_tokens"),
            visual_floors=levels["visual_floors"],
            msip_labels={k.lower(): v for k, v in levels["msip_labels"].items()},
            attachments=dict(_table(data.get("attachments", {}), "attachments")),
            # A bare string here would be read as its letters: no tool confined to the workspace.
            workspace_tools=frozenset(_names(data.get("workspace_tools", []), "workspace_tools")),
            kill_switch_hits=_positive_int(kill_switch.get("severe_hits", 2), "kill_switch.severe_hits"),
            kill_switch_window_s=_positive_int(kill_switch.get("window_s", 3600), "kill_switch.window_s"),
            max_in_flight=_positive_int(admission.get("max_in_flight", 32), "admission.max_in_flight"),
            per_principal_per_minute=_positive_int(
                admission.get("per_principal_per_minute", 120), "admission.per_principal_per_minute"
            ),
            busy_wait_s=_wait_seconds(admission.get("busy_wait_s", 10), "admission.busy_wait_s"),
            secret_residual_risk_max=_share(data.get("secret_residual_risk_max", 0.0), "secret_residual_risk_max"),
        )


def _only_switches_egress_off(old: PolicyDoc, new: PolicyDoc) -> bool:
    """Whether ``new`` differs from ``old`` only by egress going from on to off (the version may change)."""
    return (
        old.egress_enabled
        and not new.egress_enabled
        and replace(new, egress_enabled=True, version=old.version) == replace(old, version=old.version)
    )


def _flag(value, name: str) -> bool:
    """A switch from the policy file: JSON true or false, nothing else."""
    if not isinstance(value, bool):
        raise ValueError(f"policy {name} must be true or false, not {value!r}")
    return value


def _text(value, name: str) -> str:
    """A name from the policy file: a JSON string."""
    if not isinstance(value, str):
        raise ValueError(f"policy {name} must hold text, not {value!r}")
    return value


def _names(value, name: str) -> list[str]:
    """A list of names from the policy file. A bare string is refused: iterated, it would become
    its letters, and the tools or markings it was meant to list would silently not apply."""
    if not isinstance(value, list):
        raise ValueError(f"policy {name} must be a list, not {value!r}")
    return [_text(item, name) for item in value]


def _table(value, name: str) -> dict:
    """A table from the policy file: a JSON object."""
    if not isinstance(value, dict):
        raise ValueError(f"policy {name} must be an object, not {value!r}")
    return value


def _positive_int(value, name: str) -> int:
    """A limit from the policy file: a whole number of at least 1 (JSON true is not a number)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"policy {name} must be a whole number of at least 1, not {value!r}")
    return value


def _share(value, name: str) -> float:
    """A share from the policy file: a number from 0 to 1."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
        raise ValueError(f"policy {name} must be a number from 0 to 1, not {value!r}")
    return float(value)


def _wait_seconds(value, name: str) -> float:
    """A wait from the policy file: a number of seconds from 0 to 60."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 60:
        raise ValueError(f"policy {name} must be a number of seconds from 0 to 60, not {value!r}")
    return float(value)


class PolicySignatureError(RuntimeError):
    """A policy version without the signatures the two-person rule requires (ADR-37)."""


SIGNATURE_NAMESPACE = "secure-hermes-policy"


@dataclass(frozen=True)
class PolicySigners:
    """The two-person rule for policy changes (architecture §K "Insider misuse", ADR-37).

    ``allowed_signers`` is an OpenSSH allowed-signers file naming the data owners and their public
    keys. Each owner signs the exact bytes of ``policy.json`` with ``ssh-keygen -Y sign -n
    secure-hermes-policy`` (``make policy-sign``) into ``<signatures_dir>/<principal>.sig``. A version
    counts as approved when at least ``min_signers`` different principals have valid signatures."""

    allowed_signers: Path
    signatures_dir: Path
    min_signers: int = 2

    def verify(self, data: bytes) -> tuple[str, ...]:
        """The principals whose signature over ``data`` verifies (sorted, distinct)."""
        valid = []
        for sig in sorted(self.signatures_dir.glob("*.sig")) if self.signatures_dir.is_dir() else []:
            principal = sig.stem
            if not re.fullmatch(r"[A-Za-z0-9._@-]{1,64}", principal):
                continue
            cmd = ["ssh-keygen", "-Y", "verify", "-f", str(self.allowed_signers), "-I", principal]
            cmd += ["-n", SIGNATURE_NAMESPACE, "-s", str(sig)]
            try:
                ok = subprocess.run(cmd, input=data, capture_output=True, timeout=10, check=False).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
            if ok:
                valid.append(principal)
        return tuple(sorted(set(valid)))

    def stamp(self) -> tuple:
        """Modification times of the signature files, so a signature added later triggers a reload."""
        if not self.signatures_dir.is_dir():
            return ()
        return tuple((p.name, p.stat().st_mtime_ns) for p in sorted(self.signatures_dir.glob("*.sig")))


class Policy:
    """Loads ``policy.json`` and reloads it when the file changes (kill switch within seconds).

    With ``signers`` (the two-person rule, ADR-37), a version is used only when enough data owners
    signed it; an unsigned change keeps the last approved version in force and is reported in
    :attr:`rejected`. One change needs no signature: switching egress off (``egress_enabled`` true to
    false, nothing else changed), so the manual kill switch still takes effect within seconds.
    At start-up an unapproved policy is an error.
    """

    def __init__(self, path: Path, signers: PolicySigners | None = None):
        self._path = path
        self._signers = signers
        self._lock = threading.Lock()
        self._stamp: tuple = ()
        self._doc: PolicyDoc | None = None
        self.signed_by: tuple[str, ...] = ()  # who approved the version in force (signers configured)
        self.rejected: str | None = None  # why the newest file on disk is not in force, if it is not
        self.current()  # fail fast on a broken or unapproved policy at startup

    def current(self) -> PolicyDoc:
        """The policy document, re-read from disk when the file (or a signature) has changed.

        Once a version is in force, a file that cannot be read or is not a valid policy never
        fails a request. It cannot be told apart from an operator's hurried attempt to switch
        egress off, so the version in force stays in force **with egress switched off** until the
        file is valid again, and :attr:`rejected` says why (``/readyz`` shows it). At start there
        is no version to keep, so the error stops the start.
        """
        with self._lock:
            try:
                st = self._path.stat()
                stamp: tuple = (st.st_mtime_ns, st.st_size, self._signers.stamp() if self._signers else ())
                if self._doc is not None and stamp == self._stamp:
                    return self._doc
                data = self._path.read_bytes()
                doc = PolicyDoc.from_json(json.loads(data.decode("utf-8")))
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
                if self._doc is None:
                    raise
                # Content that was judged is not judged again until it changes. A file that could
                # not be read has no stamp: it is read again even if it comes back unchanged.
                self._stamp = () if isinstance(exc, OSError) else stamp
                why = "cannot be read" if isinstance(exc, OSError) else "is not a valid policy"
                rejected = f"the policy file on disk {why} ({type(exc).__name__}); egress is off until it is fixed"
                if self.rejected != rejected:
                    log.error("%s; keeping the rules of policy %s", rejected, self._doc.version)
                self._doc, self.rejected = replace(self._doc, egress_enabled=False), rejected
                return self._doc
            self._stamp = stamp
            if self._signers is None:
                self._doc, self.rejected = doc, None
            else:
                self._approve(doc, data)
            assert self._doc is not None
            return self._doc

    def _approve(self, doc: PolicyDoc, data: bytes) -> None:
        """Put ``doc`` in force if enough owners signed it, or if it only switches egress off."""
        assert self._signers is not None
        signed = self._signers.verify(data)
        if len(signed) >= self._signers.min_signers:
            self._doc, self.signed_by, self.rejected = doc, signed, None
            log.info("policy %s approved by %s", doc.version, ", ".join(signed))
            return
        if self._doc is not None and _only_switches_egress_off(self._doc, doc):
            self._doc, self.signed_by, self.rejected = doc, (), None
            log.warning("policy %s: egress switched off without signatures (allowed: fail-safe)", doc.version)
            return
        reason = (
            f"policy {doc.version} has {len(signed)} valid signature(s), {self._signers.min_signers} required"
            f"{' (' + ', '.join(signed) + ')' if signed else ''}"
        )
        if self._doc is None:
            raise PolicySignatureError(reason)
        self.rejected = reason
        log.error("%s; keeping policy %s in force", reason, self._doc.version)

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
