#!/usr/bin/env bash
# Interactive Hermes Agent chat in the terminal, with the Secure Hermes gateway as its only
# model provider. Needs the gateway running (make run, or make up).
#
#   scripts/hermes_chat.sh          (or: make hermes-chat)
set -euo pipefail
cd "$(dirname "$0")/.."

command -v hermes >/dev/null || { echo "hermes is not installed (https://github.com/NousResearch/hermes-agent)"; exit 1; }
curl -sf http://127.0.0.1:8787/readyz >/dev/null || { echo "gateway is not ready: start it with 'make run' or 'make up'"; exit 1; }

HOME_DIR="$PWD/var/hermes-home"
SESSION="cli-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$HOME_DIR" var/workspace
sed -e "s/\${SH_SESSION}/$SESSION/" -e "s|\${SH_PYTHON}|$PWD/.venv/bin/python|" deploy/hermes/config.yaml > "$HOME_DIR/config.yaml"
GATEWAY_KEY=$(grep -E '^SH_GATEWAY_KEYS=' .env | cut -d= -f2 | cut -d, -f1)

echo "Hermes -> Secure Hermes gateway (session $SESSION). Type /exit to leave."
exec env -u OPENROUTER_API_KEY -u OPENAI_API_KEY -u ANTHROPIC_API_KEY -u NOUS_API_KEY -u GEMINI_API_KEY \
    -u AZURE_OPENAI_API_KEY -u XAI_API_KEY -u DEEPSEEK_API_KEY \
    HERMES_HOME="$HOME_DIR" TERMINAL_CWD="$PWD/var/workspace" SH_GATEWAY_KEY="$GATEWAY_KEY" \
    hermes chat
