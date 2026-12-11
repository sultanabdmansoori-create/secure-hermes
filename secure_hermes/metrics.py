"""Gateway metrics in the Prometheus text exposition format (``GET /metrics``, ADR-34).

Written by hand: a few counters, gauges and one histogram need no client library. Content-free
by construction: every label comes from a fixed vocabulary (lane, level, decision, error code,
route, severity, direction, release). No principal, session, request id, file name or text is
ever a label or a value, so the endpoint can be scraped without a key on the loopback interface.

Families are declared in :data:`FAMILIES`; a name that is not declared is a programming error
(``KeyError``), so a typo cannot create a series nobody alerts on.
"""

from __future__ import annotations

import math
import threading

LATENCY_BUCKETS = (0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 45.0)  # seconds; +Inf is implied

# name -> (type, help)
FAMILIES: dict[str, tuple[str, str]] = {
    "sh_requests_total": (
        "counter",
        "Model calls admitted and decided, by decided lane, level and policy decision.",
    ),
    "sh_refusals_total": (
        "counter",
        "Requests answered with an SH_* error, by code: HTTP errors and errors inside a stream.",
    ),
    "sh_admission_refusals_total": (
        "counter",
        "Requests refused by admission control (429 SH_BUSY or SH_RATE_LIMITED), by code and route.",
    ),
    "sh_in_flight": (
        "gauge",
        "Chat and document requests in progress (admitted; response or stream not yet finished).",
    ),
    "sh_guard_hits_total": (
        "counter",
        "Values the egress guard caught in an outbound payload, by severity (severe: vault value or ID/IBAN/TRN).",
    ),
    "sh_kill_switch_trips_total": ("counter", "Times the automatic kill switch tripped."),
    "sh_kill_switch_tripped": (
        "gauge",
        "1 while the automatic kill switch keeps Confidential+ turns local (until an operator reset), else 0.",
    ),
    "sh_egress_enabled": ("gauge", "The policy's manual egress switch (egress_enabled): 1 on, 0 off."),
    "sh_request_duration_seconds": (
        "histogram",
        "End-to-end time of a model call, from arrival to the end of its response or stream, by final lane.",
    ),
    "sh_cloud_cost_usd_total": (
        "counter",
        "Cloud model cost in US dollars, from the configured per-million-token prices.",
    ),
    "sh_cloud_tokens_total": ("counter", "Cloud model tokens, by direction (input, output, cached_input)."),
    "sh_local_stage_seconds": (
        "histogram",
        "Time of one call to the on-device local model, by stage (classify, answer, vision).",
    ),
    "sh_local_calls_total": ("counter", "Calls to the on-device local model, by stage and outcome (ok, error)."),
    "sh_local_prompt_tokens_total": (
        "counter",
        "Prompt tokens the on-device model read, by cache (hit: reused from its prefix cache; miss: computed).",
    ),
    "sh_cloud_ttft_seconds": (
        "histogram",
        "Time from the start of a cloud call to its first streamed event (text, reasoning or tool call).",
    ),
    "sh_admission_wait_seconds": (
        "histogram",
        "Time a chat or document request waited for an in-flight slot before it was admitted or refused.",
    ),
    "sh_answers_total": ("counter", "Model calls answered to the end, by lane (cloud, local)."),
    "sh_local_answers_total": (
        "counter",
        "Local-lane answers by where the answering model runs (device, core42, foundry, offline).",
    ),
    "sh_local_to_device_total": (
        "counter",
        "Local answers moved to the on-device model, by why (filtered: the provider's content filter "
        "rejected the prompt; failed: the answer model was down or answered badly; safeguard: the "
        "turn may not reach the cloud provider) (ADR-40).",
    ),
    "sh_answers_withheld_total": (
        "counter",
        "Cloud answers in which the restorer withheld at least one unknown or foreign token.",
    ),
    "sh_backup_failures_total": ("counter", "Periodic encrypted backups of the audit database that failed."),
    "sh_purge_failures_total": ("counter", "Retention passes that failed; the loop runs the next one."),
    "sh_requests_recovered_total": (
        "counter",
        "Requests a crash or kill left unfinished, ended as CRASHED at start-up, by stage"
        " (before_egress, after_egress).",
    ),
    "sh_requests_resumed_total": ("counter", "Retries of a crashed or failed turn, linked by the same turn id."),
    "sh_answer_reviews_total": (
        "counter",
        "Draft answers and the users' verdicts on them (draft, approved, edited, local_requested, rejected).",
    ),
    "sh_build_info": ("gauge", "The running gateway's release, policy version and mode (value 1)."),
}

_Labels = tuple[tuple[str, str], ...]


class Metrics:
    """In-memory metric values for one gateway; thread-safe; rendered on scrape."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: dict[str, dict[_Labels, float]] = {n: {} for n, (t, _) in FAMILIES.items() if t != "histogram"}
        # histogram name -> labels -> [count per bucket..., count above the last bucket, sum]
        self._hists: dict[str, dict[_Labels, list[float]]] = {
            n: {} for n, (t, _) in FAMILIES.items() if t == "histogram"
        }
        # Series with a known vocabulary exist from the start at 0, so increase() and alerts see the
        # first event (a series that appears at 1 has no earlier sample to increase from).
        for name in (
            "sh_in_flight",
            "sh_kill_switch_trips_total",
            "sh_cloud_cost_usd_total",
            "sh_backup_failures_total",
        ):
            self._values[name][()] = 0.0
        for direction in ("input", "output", "cached_input"):
            self._values["sh_cloud_tokens_total"][_key({"direction": direction})] = 0.0
        for severity in ("severe", "other"):
            self._values["sh_guard_hits_total"][_key({"severity": severity})] = 0.0
        for cache in ("hit", "miss"):
            self._values["sh_local_prompt_tokens_total"][_key({"cache": cache})] = 0.0
        for code in ("SH_BUSY", "SH_RATE_LIMITED"):
            for route in ("chat", "documents"):
                self._values["sh_admission_refusals_total"][_key({"code": code, "route": route})] = 0.0

    # ---------------------------------------------------------------- updates

    def inc(self, name: str, amount: float = 1.0, **labels: str) -> None:
        """Add ``amount`` (≥ 0) to a counter."""
        if amount < 0:
            raise ValueError("a counter only goes up")
        key = _key(labels)
        with self._lock:
            series = self._values[name]
            series[key] = series.get(key, 0.0) + amount

    def set(self, name: str, value: float, **labels: str) -> None:
        """Set a gauge."""
        with self._lock:
            self._values[name][_key(labels)] = float(value)

    def clear(self, name: str) -> None:
        """Drop every series of a family (for an info gauge whose labels change)."""
        with self._lock:
            self._values[name].clear()

    def observe(self, name: str, value: float, **labels: str) -> None:
        """Record one observation in a histogram."""
        key = _key(labels)
        with self._lock:
            cells = self._hists[name].setdefault(key, [0.0] * (len(LATENCY_BUCKETS) + 2))
            index = next((i for i, bound in enumerate(LATENCY_BUCKETS) if value <= bound), len(LATENCY_BUCKETS))
            cells[index] += 1
            cells[-1] += value

    def cloud_call(self, input_tokens: int, output_tokens: int, cost_usd: float, cached_input_tokens: int = 0) -> None:
        """Count one finished cloud call's tokens and cost. ``cached_input``: the input tokens the
        provider's prompt cache served (a subset of ``input``; architecture §G)."""
        self.inc("sh_cloud_tokens_total", max(0, input_tokens), direction="input")
        self.inc("sh_cloud_tokens_total", max(0, cached_input_tokens), direction="cached_input")
        self.inc("sh_cloud_tokens_total", max(0, output_tokens), direction="output")
        self.inc("sh_cloud_cost_usd_total", max(0.0, cost_usd))

    def value(self, name: str, **labels: str) -> float:
        """A counter's or gauge's current value (0 when the series does not exist yet)."""
        with self._lock:
            return self._values[name].get(_key(labels), 0.0)

    # ---------------------------------------------------------------- exposition

    def render(self) -> str:
        """Every family in the Prometheus text format (version 0.0.4)."""
        lines: list[str] = []
        with self._lock:
            for name, (kind, help_text) in FAMILIES.items():
                lines.append(f"# HELP {name} {help_text}")
                lines.append(f"# TYPE {name} {kind}")
                if kind == "histogram":
                    for key, cells in sorted(self._hists[name].items()):
                        cumulative = 0.0
                        for bound, count in zip((*LATENCY_BUCKETS, math.inf), cells[:-1], strict=True):
                            cumulative += count
                            lines.append(f"{name}_bucket{_fmt_labels((*key, ('le', _num(bound))))} {_num(cumulative)}")
                        lines.append(f"{name}_sum{_fmt_labels(key)} {_num(cells[-1])}")
                        lines.append(f"{name}_count{_fmt_labels(key)} {_num(cumulative)}")
                else:
                    for key, value in sorted(self._values[name].items()):
                        lines.append(f"{name}{_fmt_labels(key)} {_num(value)}")
        return "\n".join(lines) + "\n"


CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _key(labels: dict[str, str]) -> _Labels:
    return tuple(sorted((k, str(v)) for k, v in labels.items()))


def _fmt_labels(key: _Labels) -> str:
    if not key:
        return ""
    return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in key) + "}"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _num(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if math.isnan(value):
        return "NaN"
    if float(value).is_integer() and abs(value) < 2**53:
        return str(int(value))
    return repr(float(value))
