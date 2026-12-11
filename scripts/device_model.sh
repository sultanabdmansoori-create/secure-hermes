#!/usr/bin/env bash
# The on-device model, the architecture's local model (ADR-4): llama.cpp's llama-server with
# Qwen3.5-9B (GGUF, Q4_K_M) on 127.0.0.1, OpenAI-compatible at http://127.0.0.1:$PORT/v1.
#
#   scripts/device_model.sh [start]   start it and wait until the model is loaded
#   scripts/device_model.sh stop      stop the server this script started
#   scripts/device_model.sh status    print whether it answers /health
#   scripts/device_model.sh vision    exit 0 when the running server reads images (vision projector loaded)
#
# Then run the gateway with SH_DEVICE_MODEL_URL=http://127.0.0.1:8089/v1 (make up does): turns the
# user marks Sovereign are classified by the deterministic floors and answered here, with no
# external call (ADR-33), and so are turns that fail closed or that the local-lane answer model
# does not answer (ADR-40). With SH_LOCAL_LANE=device it is the whole local lane: classification,
# residual spans, images and local-only answers (ADR-36).
#
# Settings (environment):
#   SH_DEVICE_PORT        port (default 8089)
#   SH_DEVICE_MODEL_FILE  the GGUF file (default models/Qwen3.5-9B-Q4_K_M.gguf)
#   SH_DEVICE_MODEL_NAME  the model name the API serves (default qwen3.5-9b; the gateway's default)
#   SH_DEVICE_MMPROJ      the vision projector (default models/Qwen3.5-9B-mmproj-F16.gguf); loaded when
#                         the file exists, so the device model reads images (the gateway's SH_DEVICE_VISION=1)
#   SH_DEVICE_CTX         context tokens per request (default 40960). The gateway caps input at 24,000
#                         tokens by its own estimate (characters / 3); Qwen's tokenizer counts a memo
#                         at that cap as about 27,300 (English) to 28,100 (Arabic) tokens, plus the
#                         4,096-token output cap: 32768 would leave almost no room.
#   SH_DEVICE_PARALLEL    requests served at once (default 3); each gets SH_DEVICE_CTX tokens. The gateway
#                         lets answers use all but one, so classification never waits behind them
#   LLAMA_SERVER          the llama-server binary (default: the one on PATH)
set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${SH_DEVICE_PORT:-8089}"
MODEL_FILE="${SH_DEVICE_MODEL_FILE:-models/Qwen3.5-9B-Q4_K_M.gguf}"
NAME="${SH_DEVICE_MODEL_NAME:-qwen3.5-9b}"
MMPROJ="${SH_DEVICE_MMPROJ:-models/Qwen3.5-9B-mmproj-F16.gguf}"
CTX="${SH_DEVICE_CTX:-40960}"
PARALLEL="${SH_DEVICE_PARALLEL:-3}"
PID_FILE="var/run/device-model.pid"
LOG_FILE="var/device-model.log"
URL="http://127.0.0.1:$PORT"

running_pid() {  # the pid in the pid file, if that process is still alive
  [ -f "$PID_FILE" ] || return 1
  local pid
  pid=$(cat "$PID_FILE")
  kill -0 "$pid" 2>/dev/null && echo "$pid"
}

stop() {
  local pid
  if pid=$(running_pid); then
    kill "$pid"
    for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true
    echo "stopped the device model (pid $pid)"
  else
    echo "the device model is not running (no live pid in $PID_FILE)"
  fi
  rm -f "$PID_FILE"
}

status() {
  if curl -sf "$URL/health" >/dev/null 2>&1; then
    echo "device model ready on $URL/v1 (model $NAME$(vision_on && echo ', reads images'))"
  else
    echo "device model not answering on $URL"; return 1
  fi
}

vision_on() {  # the running server has a vision projector loaded (llama-server /props)
  curl -sf "$URL/props" 2>/dev/null | python3 -c "import json,sys; sys.exit(0 if json.load(sys.stdin).get('modalities',{}).get('vision') else 1)" 2>/dev/null
}

start() {
  if pid=$(running_pid); then
    echo "device model already running (pid $pid)"; status; return
  fi
  if curl -s -o /dev/null "$URL/health" 2>/dev/null; then
    echo "something else already listens on :$PORT; stop it or set SH_DEVICE_PORT"; exit 1
  fi
  local bin="${LLAMA_SERVER:-$(command -v llama-server || true)}"
  [ -x "$bin" ] || { echo "llama-server not found (macOS: brew install llama.cpp; or set LLAMA_SERVER)"; exit 1; }
  [ -f "$MODEL_FILE" ] || { echo "model file not found: $MODEL_FILE (set SH_DEVICE_MODEL_FILE)"; exit 1; }
  mkdir -p var/run
  # bash 3.2 (macOS) treats an empty array as unbound under set -u, hence the ${a[@]+...} form below.
  local vision=() note=""
  if [ -f "$MMPROJ" ]; then vision=(--mmproj "$MMPROJ"); note=", reads images"; fi
  echo "starting the device model on $URL ($NAME, context $CTX x $PARALLEL$note)"
  # -ngl all: every layer on the GPU (Metal on Apple silicon). --reasoning off: Qwen3.5 answers
  # without a thinking block (the gateway also asks per request); deepseek format: any thinking
  # that still comes is kept out of the answer text. Sampling: Qwen's settings for non-thinking
  # use. --no-kv-unified: each slot has its own SH_DEVICE_CTX. --no-webui and 127.0.0.1: an API
  # for the gateway only, nothing for the network.
  nohup "$bin" \
    --model "$MODEL_FILE" --alias "$NAME" \
    --host 127.0.0.1 --port "$PORT" --no-webui \
    --n-gpu-layers all --flash-attn on \
    --ctx-size $((CTX * PARALLEL)) --parallel "$PARALLEL" --no-kv-unified \
    --jinja --reasoning off --reasoning-format deepseek \
    --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0 \
    ${vision[@]+"${vision[@]}"} \
    > "$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
  for _ in $(seq 1 90); do  # /health answers 503 while the weights load
    if curl -sf "$URL/health" >/dev/null 2>&1; then
      echo "  device model ready: $URL/v1 (pid $(cat "$PID_FILE")); log in $LOG_FILE"
      return 0
    fi
    kill -0 "$(cat "$PID_FILE")" 2>/dev/null || { echo "  llama-server exited; see $LOG_FILE"; rm -f "$PID_FILE"; exit 1; }
    sleep 2
  done
  echo "  the device model did not become ready in 180 s; see $LOG_FILE"; exit 1
}

case "${1:-start}" in
  start) start ;;
  stop) stop ;;
  status) status ;;
  vision) vision_on ;;   # exit 0 when the running server reads images
  *) echo "usage: $0 [start|stop|status|vision]"; exit 2 ;;
esac
