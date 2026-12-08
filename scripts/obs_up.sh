#!/usr/bin/env bash
# Start the observability stack (ADR-38): OpenTelemetry Collector, Prometheus with the §K alert
# rules, Alertmanager, Grafana with the SLO dashboard, Tempo, Loki and the blackbox prober.
# Every port is on loopback. The Grafana admin password is generated once into
# var/grafana_admin_password (mode 600) and never printed.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p var
touch var/gateway.log var/portal.log           # bind-mounted read-only into the collector
if [ ! -s var/grafana_admin_password ]; then
  umask 077
  python3 -c "import secrets; print(secrets.token_urlsafe(24))" > var/grafana_admin_password
fi
docker compose -f docker-compose.observability.yml up -d
for _ in $(seq 1 60); do
  curl -sf http://127.0.0.1:9090/-/ready >/dev/null 2>&1 && curl -sf http://127.0.0.1:3000/api/health >/dev/null 2>&1 && break
  sleep 2
done
echo "observability: Grafana http://127.0.0.1:3000 (user admin, password in var/grafana_admin_password)"
echo "               Prometheus http://127.0.0.1:9090, Alertmanager http://127.0.0.1:9093"
echo "               OTLP for the gateway: SH_OTEL_ENDPOINT=http://127.0.0.1:4318 (make up picks it up)"
