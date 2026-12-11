#!/usr/bin/env python3
"""Live check of the observability stack (ADR-38) after ``make obs-up`` and some traffic.

Asks Prometheus, Alertmanager and Grafana (and, through Grafana, Tempo and Loki) whether:

* every scrape target is up and the three front doors' probes succeed;
* the gateway's series are stored, the §K rules are loaded and Alertmanager is attached;
* the SLO dashboard and its three data sources are provisioned;
* the gateway's turns arrive as traces whose span names and attribute keys are on the allowlist;
* the gateway's and portal's log records arrive in Loki over OTLP (``secure_hermes/logship.py``);
* no value that was sent in the requests (``--canary``; defaults: the smoke test's and the demo
  photo's names and amounts) appears in any stored trace or log line.

Writes a content-free summary (counts, names, pass/fail) to ``--out``. The Grafana admin password
is read from ``var/grafana_admin_password`` and never printed.

    python scripts/obs_verify.py [--out results/observability-live-<date>] [--grafana http://127.0.0.1:3000]
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CANARIES = ["Oryx Gate", "Aisha Al Suwaidi", "58,405,000", "Halvin", "31,409,000", "خالد الشامسي", "لؤلؤة الصحراء"]
# The collector's allowlist (deploy/observability/otel-collector.yaml), checked again on what was stored.
SPAN_NAME = re.compile(r"^(turn|model_call|local\.(classify|answer|vision)|[A-Z_]+)$")
ATTR_KEY = re.compile(r"^(sh\.[a-z_]+|gen_ai\.(request\.model|usage\.[a-z_]+))$")


def _get(url: str, auth: str | None = None, raw: bool = False):
    req = urllib.request.Request(url)
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read()
    return body.decode() if raw else json.loads(body)


def _grafana_port() -> str:
    """Grafana's loopback port: SH_GRAFANA_PORT, else the port the running container publishes
    (`make obs-up` may have been started with another port because 3000 was taken), else 3000."""
    if os.environ.get("SH_GRAFANA_PORT"):
        return os.environ["SH_GRAFANA_PORT"]
    try:
        out = subprocess.run(
            ["docker", "port", "secure-hermes-observability-grafana-1", "3000/tcp"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return "3000"
    found = re.search(r":(\d+)\s*$", out.strip().splitlines()[0]) if out.strip() else None
    return found.group(1) if found else "3000"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--prometheus", default="http://127.0.0.1:9090")
    ap.add_argument("--alertmanager", default="http://127.0.0.1:9093")
    ap.add_argument("--grafana", default=f"http://127.0.0.1:{_grafana_port()}")
    ap.add_argument("--hours", type=float, default=1.0, help="how far back to read traces and logs")
    ap.add_argument("--canary", action="append", default=None, help="a value sent in the requests (repeatable)")
    ap.add_argument("--out", type=Path, default=ROOT / "results" / f"observability-live-{date.today():%Y%m%d}")
    args = ap.parse_args()
    canaries = args.canary or CANARIES
    checks: list[dict] = []

    def add(name: str, result, ok: bool) -> None:
        checks.append({"check": name, "result": result, "as_expected": bool(ok)})

    P = args.prometheus
    targets = _get(P + "/api/v1/targets")["data"]["activeTargets"]
    add(
        "every scrape target is up",
        {
            t["labels"]["job"]: sum(x["health"] == "up" for x in targets if x["labels"]["job"] == t["labels"]["job"])
            for t in targets
        },
        targets and all(t["health"] == "up" for t in targets),
    )

    def q(expr: str) -> list:
        return _get(P + "/api/v1/query?query=" + urllib.parse.quote(expr))["data"]["result"]

    probes = {
        r["metric"]["instance"].split("//", 1)[-1].split("/", 1)[0].rsplit(":", 1)[-1]: r["value"][1]
        for r in q("probe_success")
    }
    add(
        "the three front doors' probes succeed (ports)",
        probes,
        len(probes) == 3 and all(v == "1" for v in probes.values()),
    )
    series = {
        name: len(q(name))
        for name in ("sh_requests_total", "sh_local_calls_total", "sh_request_duration_seconds_count")
    }
    add("the gateway's series are stored", series, all(series.values()))
    groups = _get(P + "/api/v1/rules")["data"]["groups"]
    rules = sum(len(g["rules"]) for g in groups)
    expected = len(re.findall(r"^\s*- alert:", (ROOT / "deploy/observability/alerts.yml").read_text(), re.M))
    add("the §K alert rules are loaded", {"loaded": rules, "in alerts.yml": expected}, rules == expected and rules > 0)
    firing = sorted(r["name"] for g in groups for r in g["rules"] if r["state"] == "firing")
    add("alerts firing now (informational)", firing, True)
    ams = _get(P + "/api/v1/alertmanagers")["data"]["activeAlertmanagers"]
    add("Prometheus sends alerts to Alertmanager", len(ams), len(ams) == 1)
    am_ready = _get(args.alertmanager + "/-/ready", raw=True).strip()
    add("Alertmanager is ready", am_ready[:20], am_ready.startswith("OK"))

    G = args.grafana
    auth = "admin:" + (ROOT / "var" / "grafana_admin_password").read_text().strip()
    dashboards = [d["title"] for d in _get(G + "/api/search?type=dash-db", auth)]
    add("the SLO dashboard is provisioned", dashboards, any("Secure Hermes" in t for t in dashboards))
    sources = {d["type"]: d["uid"] for d in _get(G + "/api/datasources", auth)}
    add("Prometheus, Tempo and Loki data sources", sorted(sources), {"prometheus", "tempo", "loki"} <= set(sources))

    end = int(time.time())
    start = end - int(args.hours * 3600)
    tempo = f"{G}/api/datasources/proxy/uid/{sources.get('tempo')}"
    found = _get(f"{tempo}/api/search?limit=200&start={start}&end={end}", auth).get("traces", [])
    names: set[str] = set()
    keys: set[str] = set()
    trace_text = ""
    for t in found:
        full = _get(f"{tempo}/api/traces/{t['traceID']}", auth)
        trace_text += json.dumps(full, ensure_ascii=False)
        for b in full.get("batches", []):
            for ss in b.get("scopeSpans", []):
                for sp in ss.get("spans", []):
                    names.add(sp["name"])
                    keys.update(a["key"] for a in sp.get("attributes", []))
    roots = sum(t.get("rootTraceName") == "turn" for t in found)
    add("turns arrive as traces", {"traces": len(found), "rooted at turn": roots}, roots > 0)
    add("span names are on the allowlist", sorted(names), names and all(SPAN_NAME.match(n) for n in names))
    add("span attribute keys are on the allowlist", sorted(keys), keys and all(ATTR_KEY.match(k) for k in keys))

    loki = f"{G}/api/datasources/proxy/uid/{sources.get('loki')}"
    qs = urllib.parse.urlencode(
        {"query": '{service_name=~".+"}', "limit": "5000", "start": start * 10**9, "end": end * 10**9}
    )
    streams = _get(f"{loki}/loki/api/v1/query_range?{qs}", auth)["data"]["result"]
    lines = [v[1] for s in streams for v in s["values"]]
    components = sorted({s["stream"].get("sh_component", "") for s in streams} - {""})
    add(
        "the gateway's and portal's logs arrive in Loki over OTLP",
        {"lines": len(lines), "components": components},
        {"gateway", "portal"} <= set(components),
    )

    leaked = sorted({c for c in canaries if c in trace_text or any(c in line for line in lines)})
    add(
        "no request value in any stored trace or log line",
        {"values_checked": len(canaries), "found": len(leaked)},
        not leaked,
    )

    summary = {
        "kind": "observability live check (ADR-38)",
        "window_hours": args.hours,
        "checks": len(checks),
        "as_expected": sum(c["as_expected"] for c in checks),
        "results": checks,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    for c in checks:
        print(
            ("PASS " if c["as_expected"] else "FAIL ")
            + c["check"]
            + "  "
            + json.dumps(c["result"], ensure_ascii=False)[:160]
        )
    print(f"{summary['as_expected']}/{summary['checks']} as expected; written to {args.out}/summary.json")
    return 0 if summary["as_expected"] == summary["checks"] else 1


if __name__ == "__main__":
    sys.exit(main())
