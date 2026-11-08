#!/usr/bin/env bash
# Ask the real Hermes Agent a question through the Secure Hermes gateway.
#
#   scripts/hermes_demo.sh ["your prompt"]
#
# Uses an isolated HERMES_HOME under var/ (your ~/.hermes is untouched), removes every other
# provider key from the environment so Hermes has no route except the gateway, and runs one
# non-interactive turn. Then prints what the gateway recorded for that session (content-free).
set -euo pipefail
cd "$(dirname "$0")/.."

PROMPT=${1:-"Memo: The Coastal Development Authority awarded the contract for Operation Blue Falcon to Oryx Gate Facilities for AED 58,405,000, against Desert Pearl Systems at AED 61,200,000. Aisha Al Suwaidi, Director of Procurement, approved the award on 27 July 2027. Payments go to AE28 0358 7241 1347 0534 546. Question: which vendor won, for how much, who approved it, and by how much was it cheaper?"}

command -v hermes >/dev/null || { echo "hermes is not installed (https://github.com/NousResearch/hermes-agent)"; exit 1; }
curl -sf http://127.0.0.1:8787/healthz >/dev/null || { echo "gateway is not running: start it with 'make run'"; exit 1; }

HOME_DIR="$PWD/var/hermes-home"
SESSION="hermes-demo-$(date +%s)"
mkdir -p "$HOME_DIR" var/workspace
sed -e "s/\${SH_SESSION}/$SESSION/" -e "s|\${SH_PYTHON}|$PWD/.venv/bin/python|" deploy/hermes/config.yaml > "$HOME_DIR/config.yaml"
GATEWAY_KEY=$(grep -E '^SH_GATEWAY_KEYS=' .env | cut -d= -f2 | cut -d, -f1)

echo "== Hermes session $SESSION -> gateway http://127.0.0.1:8787 =="
env -u OPENROUTER_API_KEY -u OPENAI_API_KEY -u ANTHROPIC_API_KEY -u NOUS_API_KEY -u GEMINI_API_KEY \
    -u AZURE_OPENAI_API_KEY -u XAI_API_KEY -u DEEPSEEK_API_KEY \
    HERMES_HOME="$HOME_DIR" TERMINAL_CWD="$PWD/var/workspace" SH_GATEWAY_KEY="$GATEWAY_KEY" \
    hermes -z "$PROMPT"

echo
echo "== What the gateway recorded for this session (no content is stored) =="
sqlite3 -header -column var/dev.db \
  "SELECT r.request_id, r.level, r.level_source, r.decision, r.reason, r.model_id,
          e.input_tokens AS tok_in, e.output_tokens AS tok_out, printf('%.5f', e.cost_usd) AS usd
     FROM request r LEFT JOIN egress_record e USING (request_id)
    WHERE r.session_id LIKE '$SESSION%' ORDER BY r.created_at;"
