"""The observability stack's configuration (ADR-38) matches the code and the architecture.

* Every row of the architecture's §K alert table has a Prometheus rule with its named response.
* Every ``sh_*`` series a rule or the Grafana dashboard reads is one the gateway exports, with label
  values the code really uses; histograms are read through ``_bucket``.
* The collector's attribute allowlist keeps every attribute the tracer may set, and nothing else.
* Images are pinned by digest, ports are on loopback, and no content-bearing folder is mounted.
"""

from __future__ import annotations

import json
import re

import yaml

from secure_hermes.config import REPO_ROOT
from secure_hermes.metrics import FAMILIES, Metrics
from secure_hermes.policy import Decision
from secure_hermes.tracing import ALLOWED_ATTRIBUTES

OBS = REPO_ROOT / "deploy" / "observability"
K_ROWS = {  # §K "Metric | Collected at | Alert when | Response"
    "end-to-end-latency-p95",
    "cloud-ttft-p95",
    "local-stages-p95",
    "gpu-memory",
    "admission-queue-wait",
    "prefix-cache-hit-rate",
    "egress-guard-hits",
    "unknown-tokens",
    "local-only-blocked-share",
    "cost-per-request",
    "availability",
}
SERIES = re.compile(r"\b(sh_[a-z_]+)(\{[^}]*\})?")


def rules() -> list[dict]:
    doc = yaml.safe_load((OBS / "alerts.yml").read_text())
    return [r for g in doc["groups"] for r in g["rules"]]


def dashboard_exprs() -> list[str]:
    dash = json.loads((OBS / "grafana" / "dashboards" / "secure-hermes-slo.json").read_text())
    return [t["expr"] for p in dash["panels"] for t in p.get("targets", [])]


def test_every_k_row_has_an_alert_with_a_named_response():
    found = {r["labels"].get("k_row") for r in rules()}
    assert found >= K_ROWS
    for r in rules():
        assert r["annotations"]["response"].strip(), r["alert"]
        assert r["labels"]["severity"] in {"page", "warning", "info"}
    names = [r["alert"] for r in rules()]
    assert len(names) == len(set(names))


def _check_series(expr: str) -> None:
    for name, selector in SERIES.findall(expr):
        base = re.sub(r"_(bucket|sum|count)$", "", name)
        assert base in FAMILIES, f"{name} is not exported by the gateway"
        kind = FAMILIES[base][0]
        if kind == "histogram":
            assert name.endswith("_bucket"), f"histogram {base} must be read through _bucket"
        for label, value in re.findall(r'(\w+)=~?"([^"]*)"', selector or ""):
            _check_label(base, label, value)


def _check_label(family: str, label: str, value: str) -> None:
    sources = "\n".join(p.read_text() for p in (REPO_ROOT / "secure_hermes").rglob("*.py"))
    for v in value.split("|"):
        if label == "decision":
            assert v in {d.value for d in Decision}
        else:
            assert f'"{v}"' in sources or f"{label}={v!r}" in sources, f"{family}{{{label}={v}}} is never set"


def test_rules_and_dashboard_read_only_series_the_gateway_exports():
    for r in rules():
        _check_series(r["expr"])
    exprs = dashboard_exprs()
    assert len(exprs) >= 15
    for e in exprs:
        _check_series(e)


def test_histograms_are_rendered_with_buckets():
    m = Metrics()
    m.observe("sh_cloud_ttft_seconds", 1.2)
    m.observe("sh_admission_wait_seconds", 0.1, route="chat")
    text = m.render()
    assert 'sh_cloud_ttft_seconds_bucket{le="2.0"} 1' in text or 'sh_cloud_ttft_seconds_bucket{le="2"} 1' in text
    assert "sh_admission_wait_seconds_count" in text


def test_the_collector_keeps_exactly_the_tracer_attributes():
    cfg = yaml.safe_load((OBS / "otel-collector.yaml").read_text())
    stmt = cfg["processors"]["transform/allowlist"]["trace_statements"][0]["statements"][0]
    pattern = re.search(r'keep_matching_keys\(attributes, "(.+)"\)', stmt).group(1).replace("\\\\", "\\")
    for key in ALLOWED_ATTRIBUTES:
        assert re.fullmatch(pattern, key), key
    for key in ("content", "message", "http.request.body", "gen_ai.prompt", "gen_ai.completion", "user.email"):
        assert not re.fullmatch(pattern, key), key
    assert cfg["service"]["pipelines"]["traces"]["processors"][:3] == [
        "memory_limiter",
        "filter/allowlist",
        "transform/allowlist",
    ]


def test_compose_pins_images_binds_loopback_and_mounts_no_content():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.observability.yml").read_text())
    for name, svc in compose["services"].items():
        assert re.search(r":[\w.-]+@sha256:[0-9a-f]{64}$", svc["image"]), name
        for port in svc.get("ports", []):
            assert port.startswith("127.0.0.1:"), (name, port)
        for vol in svc.get("volumes", []):
            src = vol.split(":", 1)[0]
            assert src != "./var" and not src.startswith(("./var/uploads", "./var/workspace", "./var/dev.db")), vol
            assert not src.startswith("./var"), vol  # logs arrive over OTLP; nothing from var/ is mounted
        assert svc.get("read_only") is True and svc.get("cap_drop") == ["ALL"], name
    assert "GF_SECURITY_ADMIN_PASSWORD__FILE" in compose["services"]["grafana"]["environment"]


def test_logs_arrive_over_otlp_and_metric_names_match_the_rules():
    """The collector reads no log file (Docker Desktop kept stale views of bind-mounted files): the
    gateway and portal send log records over OTLP, and up.sh gives the portal the endpoint too.
    Its own metrics are exported without unit suffixes, the names the alert rules use."""
    config = yaml.safe_load((REPO_ROOT / "deploy/observability/otel-collector.yaml").read_text())
    assert "filelog" not in config["receivers"]
    assert config["service"]["pipelines"]["logs"]["receivers"] == ["otlp"]
    reader = config["service"]["telemetry"]["metrics"]["readers"][0]["pull"]["exporter"]["prometheus"]
    assert reader.get("without_units") is True
    up = (REPO_ROOT / "scripts" / "up.sh").read_text()
    assert re.search(r'SH_OTEL_ENDPOINT="\$OTEL" nohup \.venv/bin/secure-hermes-portal', up)


def test_prometheus_scrapes_the_gateway_and_probes_every_front_door():
    cfg = yaml.safe_load((OBS / "prometheus.yml").read_text())
    jobs = {j["job_name"]: j for j in cfg["scrape_configs"]}
    assert {"sh-gateway", "otel-collector", "blackbox"} <= set(jobs)
    targets = jobs["blackbox"]["static_configs"][0]["targets"]
    assert any(":8787/healthz" in t for t in targets) and any(":8080/" in t for t in targets)
    assert any(":8090/" in t for t in targets)
    assert cfg["rule_files"] == ["/etc/prometheus/alerts.yml"]
