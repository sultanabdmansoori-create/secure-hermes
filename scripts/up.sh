#!/usr/bin/env bash
# Start the whole stack locally:
#   Open WebUI :8090 (multi-user) ─┐
#   portal :8080 (classic page)  ──┴─> portal API -> Hermes API server :8642 -> gateway :8787 -> cloud
#
#   scripts/up.sh        (or: make up)      then open http://127.0.0.1:8090 (or the classic page on :8080)
#   SH_OFFLINE=1 scripts/up.sh (or: make up-offline)   simulated models, no provider keys
#   SH_NO_WEBUI=1 scripts/up.sh                         without Open WebUI
#   SH_NO_DEVICE=1 scripts/up.sh                        without the on-device model (Sovereign and fail-closed turns are refused)
#   scripts/down.sh      (or: make down)
#
# Open WebUI runs from its own environment (.venv-webui, `make webui-install`) with its data in
# var/webui and the settings of deploy/webui/open-webui.env; scripts/webui_setup.py installs the
# Secure Hermes functions into it at every start.
# The on-device model (ADR-33) starts when llama-server and models/Qwen3.5-9B-Q4_K_M.gguf are both
# present: Sovereign turns are then answered on this machine with no external call.
# Hermes runs from an isolated HERMES_HOME (var/hermes-api-home); your ~/.hermes is untouched.
# A gateway that is already running is reused. Logs and pid files go to var/.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p var/run

env_get() { { grep -E "^$1=" .env || true; } | head -1 | cut -d= -f2- ; }
GATEWAY_KEY=$(env_get SH_GATEWAY_KEYS | cut -d, -f1)
HERMES_KEY=$(env_get SH_HERMES_API_KEY)
[ -n "$GATEWAY_KEY" ] && [ -n "$HERMES_KEY" ] || { echo "Set SH_GATEWAY_KEYS and SH_HERMES_API_KEY in .env"; exit 1; }
command -v hermes >/dev/null || { echo "hermes (Hermes Agent) is not installed"; exit 1; }

wait_for() {  # url, name, seconds[, text the answer must contain: another server may share the port]
  for _ in $(seq 1 "$3"); do
    curl -sf "$1" 2>/dev/null | grep -q -- "${4:-}" && { echo "  $2 ready"; return 0; }; sleep 2
  done
  echo "  $2 did not become ready; see var/*.log"; exit 1
}
is_portal() { curl -sf http://127.0.0.1:8080/api/health 2>/dev/null | grep -q '"hermes"'; }

# 0. On-device model (Qwen3.5-9B, the architecture's local model), when it can run here: it answers
#    Sovereign turns, so nothing of theirs leaves the machine (ADR-33). The local lane itself is
#    Core42, in-country and about 1 s a call (ADR-40); SH_LOCAL_LANE=device makes the device the lane.
DEVICE_URL=""
DEVICE_FILE="${SH_DEVICE_MODEL_FILE:-models/Qwen3.5-9B-Q4_K_M.gguf}"
if [ "${SH_NO_DEVICE:-}" = "1" ]; then
  echo "on-device model skipped (SH_NO_DEVICE=1): Sovereign turns and turns that fail closed are refused with 503 (ADR-41)"
elif ! command -v "${LLAMA_SERVER:-llama-server}" >/dev/null || [ ! -f "$DEVICE_FILE" ]; then
  echo "on-device model not available (llama-server or $DEVICE_FILE missing): Sovereign turns and turns that fail closed are refused with 503 (ADR-41)"
else
  scripts/device_model.sh start
  DEVICE_URL="http://127.0.0.1:${SH_DEVICE_PORT:-8089}/v1"
  # Sovereign turns' images are read on the device when its vision projector is loaded.
  if [ -z "${SH_DEVICE_VISION:-}" ] && scripts/device_model.sh vision; then
    export SH_DEVICE_VISION=1
    echo "  the device model reads Sovereign turns' images (vision projector loaded)"
  fi
fi

# One content-free trace per turn, and the gateway's and portal's log records, go to the
# OpenTelemetry Collector when the observability stack (make obs-up) is running (ADR-38).
OTEL="${SH_OTEL_ENDPOINT:-$(env_get SH_OTEL_ENDPOINT)}"
if [ -z "$OTEL" ] && curl -s -o /dev/null -m 2 -X POST -H 'Content-Type: application/json' -d '{}' \
    http://127.0.0.1:4318/v1/traces 2>/dev/null; then
  OTEL=http://127.0.0.1:4318
  echo "traces and logs go to the OpenTelemetry Collector on :4318"
fi

# 1. Gateway
if curl -sf http://127.0.0.1:8787/healthz >/dev/null 2>&1; then
  echo "gateway already running on :8787 (reused)"
else
  echo "starting gateway on :8787 (loading GLiNER takes ~20 s)"
  SH_DB_PATH=var/dev.db SH_DEVICE_MODEL_URL="${DEVICE_URL:-$(env_get SH_DEVICE_MODEL_URL)}" \
    SH_DEVICE_PARALLEL="${SH_DEVICE_PARALLEL:-3}" SH_OTEL_ENDPOINT="$OTEL" \
    nohup .venv/bin/secure-hermes > var/gateway.log 2>&1 &
  echo $! > var/run/gateway.pid
fi
wait_for http://127.0.0.1:8787/readyz gateway 90
MODE=$(curl -sf http://127.0.0.1:8787/readyz | python3 -c "import json,sys; print(json.load(sys.stdin).get('mode','live'))")
if [ "${SH_OFFLINE:-}" = "1" ] && [ "$MODE" != "offline-simulated" ]; then
  echo "  the running gateway uses the real models; stop it (scripts/down.sh) to start in offline mode"; exit 1
fi
[ "$MODE" = "offline-simulated" ] && echo "  OFFLINE MODE: Core42 and Azure Foundry are simulated (secure_hermes/offline.py)"

# 2. Hermes API server, pinned to the gateway
SESSION="portal-$(date +%Y%m%d-%H%M%S)"
HOME_DIR="$PWD/var/hermes-api-home"
mkdir -p "$HOME_DIR" var/workspace
sed -e "s/\${SH_SESSION}/$SESSION/" -e "s|\${SH_PYTHON}|$PWD/.venv/bin/python|" deploy/hermes/config.yaml > "$HOME_DIR/config.yaml"
if curl -sf http://127.0.0.1:8642/health >/dev/null 2>&1; then
  echo "something already listens on :8642; stop it first (scripts/down.sh)"; exit 1
fi
# Skills (ADR-35): the curated set in var/skills (Anthropic's document skills and secure-files)
# replaces the ~90 Hermes ships, which mostly assume a terminal or web access. Hermes copies its
# "bundled" skills into its home at start; HERMES_BUNDLED_SKILLS makes var/skills that set. Skills
# Hermes copied there before are moved aside once (kept, not deleted).
[ -d var/skills ] || scripts/install_skills.sh || echo "  skills not installed (no network?); files can still be made"
if [ -f "$HOME_DIR/skills/.bundled_manifest" ] && [ ! -f "$HOME_DIR/skills/.secure-hermes" ]; then
  mv "$HOME_DIR/skills" "$HOME_DIR/skills.hermes-bundled-$(date +%Y%m%d)"
fi
mkdir -p "$HOME_DIR/skills" var/skills && touch "$HOME_DIR/skills/.secure-hermes"
echo "starting Hermes API server on :8642 (session $SESSION)"
env -u OPENROUTER_API_KEY -u OPENAI_API_KEY -u ANTHROPIC_API_KEY -u NOUS_API_KEY -u GEMINI_API_KEY \
    -u AZURE_OPENAI_API_KEY -u XAI_API_KEY -u DEEPSEEK_API_KEY \
    HERMES_HOME="$HOME_DIR" HERMES_BUNDLED_SKILLS="$PWD/var/skills" \
    TERMINAL_CWD="$PWD/var/workspace" SH_GATEWAY_KEY="$GATEWAY_KEY" \
    API_SERVER_ENABLED=true API_SERVER_KEY="$HERMES_KEY" API_SERVER_HOST=127.0.0.1 API_SERVER_PORT=8642 \
    nohup hermes gateway run > var/hermes-api.log 2>&1 &
echo $! > var/run/hermes.pid
wait_for http://127.0.0.1:8642/health "Hermes API server" 60

# 3. Portal. Another server may listen on *:8080 (seen: Caddy for another project); the portal's
# 127.0.0.1:8080 takes loopback traffic from it while the portal runs, so it can still start, but
# readiness checks the portal's own answer, and Open WebUI's pipe checks the portal's service key.
if is_portal; then echo "a Secure Hermes portal already listens on :8080; stop it first (scripts/down.sh)"; exit 1; fi
if curl -s -o /dev/null --max-time 2 http://127.0.0.1:8080/ 2>/dev/null; then
  echo "  note: another server also listens on :8080; open http://127.0.0.1:8080 (not localhost) for the portal"
fi
echo "starting portal on :8080"
SH_PORTAL_SESSION="$SESSION" SH_OTEL_ENDPOINT="$OTEL" nohup .venv/bin/secure-hermes-portal > var/portal.log 2>&1 &
echo $! > var/run/portal.pid
wait_for http://127.0.0.1:8080/api/health portal 30 '"hermes"'

# 4. Open WebUI, the multi-user front end (ADR-32)
WEBUI=""
if [ "${SH_NO_WEBUI:-}" = "1" ]; then
  echo "Open WebUI skipped (SH_NO_WEBUI=1)"
elif [ ! -x .venv-webui/bin/open-webui ]; then
  echo "Open WebUI is not installed (make webui-install); only the classic page is up"
elif curl -sf http://127.0.0.1:8090/health >/dev/null 2>&1; then
  echo "something already listens on :8090; stop it first (scripts/down.sh)"; exit 1
else
  WEBUI_SECRET=$(env_get WEBUI_SECRET_KEY)
  ADMIN_EMAIL=$(env_get SH_WEBUI_ADMIN_EMAIL)
  ADMIN_PASSWORD=$(env_get SH_WEBUI_ADMIN_PASSWORD)
  [ -n "$WEBUI_SECRET" ] && [ -n "$ADMIN_EMAIL" ] && [ -n "$ADMIN_PASSWORD" ] && [ -n "$(env_get SH_PORTAL_SERVICE_KEY)" ] \
    || { echo "Set WEBUI_SECRET_KEY, SH_WEBUI_ADMIN_EMAIL/PASSWORD and SH_PORTAL_SERVICE_KEY in .env (scripts/init_env.py)"; exit 1; }
  echo "starting Open WebUI on :8090 (first start creates var/webui; about 30 s)"
  mkdir -p var/webui
  (
    set -a; . deploy/webui/open-webui.env; set +a
    env -u OPENROUTER_API_KEY -u OPENAI_API_KEY -u ANTHROPIC_API_KEY -u GEMINI_API_KEY -u AZURE_OPENAI_API_KEY \
        DATA_DIR="$PWD/var/webui" WEBUI_SECRET_KEY="$WEBUI_SECRET" \
        WEBUI_ADMIN_EMAIL="$ADMIN_EMAIL" WEBUI_ADMIN_PASSWORD="$ADMIN_PASSWORD" \
        nohup .venv-webui/bin/open-webui serve --host 127.0.0.1 --port 8090 > var/webui.log 2>&1 &
    echo $! > var/run/webui.pid
  )
  wait_for http://127.0.0.1:8090/health "Open WebUI" 120
  .venv/bin/python scripts/webui_setup.py --url http://127.0.0.1:8090 --portal http://127.0.0.1:8080 \
    || { echo "  Open WebUI setup failed; see above and var/webui.log"; exit 1; }
  WEBUI="http://127.0.0.1:8090"
fi

echo
[ -n "$WEBUI" ] && echo "Secure Hermes is up:  $WEBUI   (sign in as $(env_get SH_WEBUI_ADMIN_EMAIL); password in .env)"
echo "Classic page:         http://127.0.0.1:8080"
echo "Local lane:           ${SH_LOCAL_LANE:-core42} classifies and reads images; local-only answers per config/models.json (ADR-40)"
[ -n "$DEVICE_URL" ] && echo "On-device model:      $DEVICE_URL (Sovereign and fail-closed turns are answered on this machine)"
echo "Stop with:            scripts/down.sh   (or make down)"
