#!/usr/bin/env bash
# Start the observability stack (ADR-38): OpenTelemetry Collector, Prometheus with the §K alert
# rules, Alertmanager, Grafana with the SLO dashboard, Tempo, Loki and the blackbox prober.
# Every port is on loopback. The Grafana admin password is generated once into
# var/grafana_admin_password (mode 600) and never printed.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p var
if [ ! -s var/grafana_admin_password ]; then
  umask 077
  python3 -c "import secrets; print(secrets.token_urlsafe(24))" > var/grafana_admin_password
fi
GRAFANA_PORT="${SH_GRAFANA_PORT:-3000}"
# Docker binds 127.0.0.1:PORT even when another program listens on *:PORT, and would then take that
# program's loopback traffic: refuse rather than share the port.
if [ -z "${SH_GRAFANA_PORT:-}" ] && ! docker ps --format '{{.Names}}' | grep -q '^secure-hermes-observability-grafana-1$' \
    && lsof -nP -iTCP:3000 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "port 3000 is taken on this host: set SH_GRAFANA_PORT (for example SH_GRAFANA_PORT=3001 make obs-up)"; exit 1
fi
export SH_GRAFANA_PORT="$GRAFANA_PORT"
docker compose -f docker-compose.observability.yml up -d
for _ in $(seq 1 60); do
  curl -sf http://127.0.0.1:9090/-/ready >/dev/null 2>&1 && curl -sf "http://127.0.0.1:${GRAFANA_PORT}/api/health" >/dev/null 2>&1 && break
  sleep 2
done
echo "observability: Grafana http://127.0.0.1:${GRAFANA_PORT} (user admin, password in var/grafana_admin_password)"
echo "               Prometheus http://127.0.0.1:9090, Alertmanager http://127.0.0.1:9093"
echo "               OTLP for the gateway: SH_OTEL_ENDPOINT=http://127.0.0.1:4318 (make up picks it up)"
