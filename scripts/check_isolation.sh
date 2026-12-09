#!/usr/bin/env bash
# Live check of the container network rule (ADR-39) on docker-compose.yml's own networks with the
# real egress proxy. Writes a content-free summary (provider hosts as provider-1/2) to OUT, then
# tears the stack down.
#
#   scripts/check_isolation.sh [OUT]          a probe in the gateway's seat (deploy/isolation-check.compose.yml);
#                                             needs only the pinned Python base image
#   scripts/check_isolation.sh --real [OUT]   the real gateway image in its seat (deploy/isolation-check.real.compose.yml);
#                                             the probe runs inside it, then a real turn goes through it
#                                             (scripts/smoke.py); needs `docker compose build sh-gateway`
set -euo pipefail
cd "$(dirname "$0")/.."
MODE=probe
if [ "${1:-}" = "--real" ]; then MODE=real; shift; fi
if [ "$MODE" = real ]; then
  OVERRIDE=deploy/isolation-check.real.compose.yml
  OUT="${1:-results/isolation-check-real-$(date +%Y%m%d)}"
else
  OVERRIDE=deploy/isolation-check.compose.yml
  OUT="${1:-results/isolation-check-$(date +%Y%m%d)}"
fi
PROJECT=sh-isolation-check
compose() { docker compose -p "$PROJECT" -f docker-compose.yml -f "$OVERRIDE" "$@"; }
trap 'compose down -v --remove-orphans >/dev/null 2>&1 || true' EXIT   # -v: the check's own audit volume

compose up -d --no-build --quiet-pull
FRONT_PATH=/
if [ "$MODE" = real ]; then
  FRONT_PATH=/healthz
  for _ in $(seq 1 150); do   # up to 5 minutes: the real gateway loads GLiNER before it is ready
    curl -s http://127.0.0.1:18787/readyz 2>/dev/null | grep -q '"ready": *true' && break
    sleep 2
  done
else
  for _ in $(seq 1 30); do
    curl -sf http://127.0.0.1:18787/ >/dev/null 2>&1 && break
    sleep 1
  done
fi
mkdir -p "$OUT"

# The front door: the host reaches the gateway's seat only through the proxy's forward.
front=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:18787$FRONT_PATH" || true)
gateway_ports=$(docker port "$(compose ps -q sh-gateway)" | wc -l | tr -d ' ')
internal=$(docker network inspect "${PROJECT}_app" --format '{{.Internal}}')
proxy_nets=$(docker inspect "$(compose ps -q egress-proxy)" --format '{{len .NetworkSettings.Networks}}')
gateway_nets=$(docker inspect "$(compose ps -q sh-gateway)" --format '{{len .NetworkSettings.Networks}}')
gateway_image=$(docker inspect "$(compose ps -q sh-gateway)" --format '{{.Config.Image}}')

set +e
if [ "$MODE" = real ]; then
  compose exec -T sh-gateway python -I - --check < scripts/isolation_probe.py > "$OUT/probe.json"
  curl -s http://127.0.0.1:18787/readyz > "$OUT/readyz.json"
  # One English streamed and one Arabic turn through the containerised gateway: only PASS/FAIL lines kept.
  .venv/bin/python scripts/smoke.py --url http://127.0.0.1:18787 2>&1 | grep -E '^\[(PASS|FAIL)\]' > "$OUT/smoke.txt"
else
  compose exec -T sh-gateway python -I /probe/isolation_probe.py --check > "$OUT/probe.json"
fi
set -e

python3 - "$OUT" "$MODE" "$OVERRIDE" "$PROJECT" "$front" "$gateway_ports" "$internal" "$proxy_nets" "$gateway_nets" "$gateway_image" <<'EOF'
import json, os, re, subprocess, sys
from urllib.parse import urlsplit
out, mode, override, project, front, gw_ports, internal, proxy_nets, gw_nets, gw_image = sys.argv[1:]
probe = json.load(open(f"{out}/probe.json"))
seat = "the gateway" if mode == "real" else "the gateway seat"
checks = [
    {"check": "the app network is internal (no route out)", "result": internal, "as_expected": internal == "true"},
    {"check": f"{seat} is on one network only", "result": int(gw_nets), "as_expected": gw_nets == "1"},
    {"check": "the egress proxy is on both networks", "result": int(proxy_nets), "as_expected": proxy_nets == "2"},
    {"check": f"{seat} publishes no port", "result": int(gw_ports), "as_expected": gw_ports == "0"},
    {"check": f"the host reaches {seat} through the proxy's forward", "result": int(front), "as_expected": front == "200"},
]
if mode == "real":
    checks.append({"check": "the seat holds the built gateway image", "result": gw_image, "as_expected": gw_image.startswith("secure-hermes/gateway:")})
checks += probe["results"]

# The proxy's decisions, with the provider hosts written as provider-1/2 (from the endpoints in .env).
hosts = []
for line in open(".env"):
    key, _, value = line.strip().partition("=")
    if key in ("CORE42_ENDPOINT", "AZURE_FOUNDRY_ENDPOINT"):
        hosts.append((urlsplit(value.strip().strip('"')).hostname or "").lower())
logs = subprocess.run(["docker", "compose", "-p", project, "-f", "docker-compose.yml", "-f", override, "logs", "egress-proxy"],
                      capture_output=True, text=True).stdout
decisions = {"allow": 0, "deny": 0}
connect_allowed = [0] * len(hosts)
for line in logs.splitlines():
    m = re.search(r"\b(CONNECT|GET|POST|PUT|DELETE|HEAD) (\S+):(\d+) (allow|deny)\b", line)
    if not m:
        continue
    decisions[m.group(4)] += 1
    if m.group(1) == "CONNECT" and m.group(4) == "allow" and m.group(2).lower() in hosts:
        connect_allowed[hosts.index(m.group(2).lower())] += 1

if mode == "real":
    ready = json.load(open(f"{out}/readyz.json"))
    keep = {k: v for k, v in (ready.get("checks") or {}).items() if isinstance(v, bool)}
    open(f"{out}/readyz.json", "w").write(json.dumps({"ready": ready.get("ready"), "mode": ready.get("mode"), "checks": keep}, indent=2) + "\n")
    checks.append({"check": "the real gateway is ready (GLiNER, policy, local model)", "result": {"ready": ready.get("ready"), **keep},
                   "as_expected": ready.get("ready") is True})
    checks.append({"check": "the real gateway reaches the on-device model through the proxy", "result": keep.get("device_model"),
                   "as_expected": keep.get("device_model") is True})
    smoke = [l.strip() for l in open(f"{out}/smoke.txt") if l.strip()]
    lanes = re.findall(r"lane=(\w+)", " ".join(smoke))
    checks.append({"check": "real turns (English streamed, Arabic) answered through the containerised gateway",
                   "result": {"passed": sum(l.startswith("[PASS]") for l in smoke), "of": len(smoke), "lanes": lanes},
                   "as_expected": len(smoke) == 2 and all(l.startswith("[PASS]") for l in smoke)})
    checks.append({"check": "the gateway's model calls left through the proxy, to both providers",
                   "result": {f"provider-{i + 1}": n for i, n in enumerate(connect_allowed)},
                   "as_expected": bool(connect_allowed) and all(n > 0 for n in connect_allowed)})
    os.remove(f"{out}/smoke.txt")  # its lines are summarised above; answers are never kept

summary = {
    "kind": "isolation-check (ADR-39)",
    "mode": "the real gateway image in its seat" if mode == "real" else "a probe in the gateway's seat",
    "compose": ["docker-compose.yml", override],
    "proxy_decisions": decisions,
    "checks": len(checks),
    "as_expected": sum(c["as_expected"] for c in checks),
    "results": checks,
}
json.dump(summary, open(f"{out}/summary.json", "w"), indent=2, ensure_ascii=False)
for c in checks:
    print(("PASS " if c["as_expected"] else "FAIL ") + c["check"])
print(f"{summary['as_expected']}/{summary['checks']} as expected; written to {out}/summary.json")
sys.exit(0 if summary["as_expected"] == summary["checks"] else 1)
EOF
