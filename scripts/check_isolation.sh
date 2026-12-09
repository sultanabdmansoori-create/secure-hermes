#!/usr/bin/env bash
# Live check of the container network rule (ADR-39): docker-compose.yml's networks with the real
# egress proxy and a probe in the gateway's seat (deploy/isolation-check.compose.yml). Writes a
# content-free summary (provider hosts as provider-1/2) to OUT, then tears the stack down.
#   scripts/check_isolation.sh [OUT]      default results/isolation-check-<date>
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:-results/isolation-check-$(date +%Y%m%d)}"
PROJECT=sh-isolation-check
compose() { docker compose -p "$PROJECT" -f docker-compose.yml -f deploy/isolation-check.compose.yml "$@"; }
trap 'compose down --remove-orphans >/dev/null 2>&1 || true' EXIT

compose up -d --no-build --quiet-pull
for _ in $(seq 1 30); do
  curl -sf http://127.0.0.1:18787/ >/dev/null 2>&1 && break
  sleep 1
done
mkdir -p "$OUT"

# The front door: the host reaches the gateway's seat only through the proxy's forward.
front=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:18787/ || true)
gateway_ports=$(docker port "$(compose ps -q sh-gateway)" | wc -l | tr -d ' ')
internal=$(docker network inspect "${PROJECT}_app" --format '{{.Internal}}')
proxy_nets=$(docker inspect "$(compose ps -q egress-proxy)" --format '{{len .NetworkSettings.Networks}}')
gateway_nets=$(docker inspect "$(compose ps -q sh-gateway)" --format '{{len .NetworkSettings.Networks}}')

set +e
compose exec -T sh-gateway python -I /probe/isolation_probe.py --check > "$OUT/probe.json"
probe_rc=$?
set -e
denies=$(compose logs egress-proxy 2>/dev/null | grep -c " deny" || true)
allows=$(compose logs egress-proxy 2>/dev/null | grep -c " allow" || true)

python3 - "$OUT" "$front" "$gateway_ports" "$internal" "$proxy_nets" "$gateway_nets" "$probe_rc" "$denies" "$allows" <<'EOF'
import json, sys
out, front, gw_ports, internal, proxy_nets, gw_nets, rc, denies, allows = sys.argv[1:]
probe = json.load(open(f"{out}/probe.json"))
topology = [
    {"check": "the app network is internal (no route out)", "result": internal, "as_expected": internal == "true"},
    {"check": "the gateway seat is on one network only", "result": int(gw_nets), "as_expected": gw_nets == "1"},
    {"check": "the egress proxy is on both networks", "result": int(proxy_nets), "as_expected": proxy_nets == "2"},
    {"check": "the gateway seat publishes no port", "result": int(gw_ports), "as_expected": gw_ports == "0"},
    {"check": "the host reaches the gateway seat through the proxy's forward", "result": int(front), "as_expected": front == "200"},
]
checks = topology + probe["results"]
summary = {
    "kind": "isolation-check (ADR-39)",
    "compose": ["docker-compose.yml", "deploy/isolation-check.compose.yml"],
    "proxy_log_lines": {"allow": int(allows), "deny": int(denies)},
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
