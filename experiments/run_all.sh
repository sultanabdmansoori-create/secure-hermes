#!/usr/bin/env bash
# Reproduce EXP-1 and EXP-2 on one machine with llama.cpp (Metal or CUDA build).
# Usage: ./run_all.sh [path/to/model.gguf]
set -euo pipefail
cd "$(dirname "$0")"
MODEL="${1:-../models/Qwen3.5-9B-Q4_K_M.gguf}"
PY=../.venv/bin/python
RES=results
mkdir -p "$RES"

{
  echo "date: $(date -u +%FT%TZ)"
  echo "host: $(sysctl -n machdep.cpu.brand_string 2>/dev/null || uname -m), $(($(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1073741824)) GB"
  echo "os: $(sw_vers -productVersion 2>/dev/null || uname -r)"
  echo "llama.cpp: $(llama-server --version 2>&1 | head -1)"
  echo "model: $MODEL sha256=$(shasum -a 256 "$MODEL" | cut -d' ' -f1)"
  $PY -c "import gliner, torch, transformers; print('gliner', gliner.__version__, 'torch', torch.__version__, 'transformers', transformers.__version__)"
} | tee "$RES/env.txt"

# Raw single-stream prefill/decode speed (baseline for extrapolating to other hardware).
llama-bench -m "$MODEL" -p 512,2048 -n 128 -r 3 -o json > "$RES/exp2_llama_bench.json"

# One server for both experiments: 16 slots x 4,096 tokens, continuous batching, JSON-schema grammars.
llama-server -m "$MODEL" -np 16 -c 65536 --port 8080 --metrics --jinja > "$RES/llama_server.log" 2>&1 &
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true' EXIT
until curl -sf http://127.0.0.1:8080/health >/dev/null; do sleep 2; done

$PY make_dataset.py
$PY run_exp1.py --llm http://127.0.0.1:8080 --concurrency 4 --no-think | tee "$RES/exp1_stdout.txt"
$PY rescore_compare.py
$PY run_hint_variants.py --concurrency 4 | tee "$RES/exp1b_stdout.txt"
$PY bench_serving.py --levels 1,4,8 --configs doc-first:cache,doc-first:nocache --per-worker 2 | tee "$RES/exp2_stdout.txt"
$PY bench_serving.py --levels 1 --configs instr-first:cache --per-worker 2 --out "$RES/exp2_instr_first.json"
$PY bench_serving.py --levels 1 --configs doc-first:cache --per-worker 2 --extract-max-tokens 512 --out "$RES/exp2_json512.json"
grep -E "model buffer size|KV buffer size|compute buffer size|recurrent|n_ctx_seq" "$RES/llama_server.log" > "$RES/exp2_memory.txt" || true
