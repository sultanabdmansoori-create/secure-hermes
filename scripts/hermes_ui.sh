#!/usr/bin/env bash
# Hermes Agent's own web UI (dashboard + chat), pinned to the Secure Hermes gateway.
#
#   scripts/hermes_ui.sh        (or: make hermes-ui)   then open http://127.0.0.1:9119
#
# Runs Hermes from an isolated HERMES_HOME (var/hermes-ui-home), so your ~/.hermes and any Hermes
# Desktop setup are untouched. Every model call (chat, vision, compression, titles) goes to the
# gateway; the secure_docs MCP tool lets Hermes read any local file type. Needs `make run` or `make up`.
set -euo pipefail
cd "$(dirname "$0")/.."
command -v hermes >/dev/null || { echo "hermes is not installed"; exit 1; }
curl -sf http://127.0.0.1:8787/readyz >/dev/null || { echo "gateway is not ready: start it with 'make run' or 'make up'"; exit 1; }

HOME_DIR="$PWD/var/hermes-ui-home"
SESSION="ui-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$HOME_DIR" var/workspace var/run var/uploads
sed -e "s/\${SH_SESSION}/$SESSION/" -e "s|\${SH_PYTHON}|$PWD/.venv/bin/python|" deploy/hermes/config.yaml > "$HOME_DIR/config.yaml"
GATEWAY_KEY=$(grep -E '^SH_GATEWAY_KEYS=' .env | cut -d= -f2 | cut -d, -f1)

echo "Hermes web UI -> Secure Hermes gateway (session $SESSION): http://127.0.0.1:9119"
exec env -u OPENROUTER_API_KEY -u OPENAI_API_KEY -u ANTHROPIC_API_KEY -u NOUS_API_KEY -u GEMINI_API_KEY \
    -u AZURE_OPENAI_API_KEY -u XAI_API_KEY -u DEEPSEEK_API_KEY \
    HERMES_HOME="$HOME_DIR" TERMINAL_CWD="$PWD/var/workspace" SH_GATEWAY_KEY="$GATEWAY_KEY" HERMES_DASHBOARD_TUI=1 \
    hermes dashboard --tui --no-open --port 9119 --host 127.0.0.1
