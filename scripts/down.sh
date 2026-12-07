#!/usr/bin/env bash
# Stop what scripts/up.sh started (a gateway that up.sh reused is left running).
cd "$(dirname "$0")/.."
for name in webui portal hermes gateway; do
  f="var/run/$name.pid"
  [ -f "$f" ] || continue
  pid=$(cat "$f")
  if kill "$pid" 2>/dev/null; then echo "stopped $name (pid $pid)"; fi
  rm -f "$f"
done
[ -f var/run/device-model.pid ] && scripts/device_model.sh stop
exit 0
