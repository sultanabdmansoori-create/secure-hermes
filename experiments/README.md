# Secure Hermes — validation experiments (§L of the architecture)

Reproducible evidence for §L of the architecture document *Mask Locally, Reason Globally: Secure
Hermes Production Architecture*. Everything runs on one machine with llama.cpp; no cloud API key is
needed (the local model stands in for the cloud model in EXP-1).

| File | Purpose |
|---|---|
| `experiments/make_dataset.py` | Seeded synthetic bilingual set: 96 memos (48 English, 48 Arabic), 840 gold spans |
| `experiments/veil_core.py` | Prototype core: rules, dictionary, GLiNER, local-LLM pass, AES-GCM vault, mask, restore |
| `experiments/run_exp1.py` | EXP-1: detection ablation + six-arm mask → reason → restore round trip |
| `experiments/rescore_compare.py` | Strict re-score of the "which offer is lower" questions |
| `experiments/bench_serving.py` | EXP-2: two-call local workload, prefix caching and concurrency on llama-server |
| `experiments/results/` | Raw outputs, CSV/JSONL per item, summaries, server log, environment |

## Run

```bash
uv venv --python 3.12 .venv-exp          # its own environment: the gateway uses .venv with pinned versions
VIRTUAL_ENV=.venv-exp uv pip install gliner presidio-analyzer presidio-anonymizer cryptography faker httpx numpy pandas sentencepiece tiktoken protobuf
brew install llama.cpp                       # build 11669 was used
.venv-exp/bin/hf download unsloth/Qwen3.5-9B-GGUF Qwen3.5-9B-Q4_K_M.gguf --local-dir models
# sha256 03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8
cd experiments
llama-server -m ../models/Qwen3.5-9B-Q4_K_M.gguf -np 16 -c 65536 --port 8080 --metrics --jinja &
../.venv-exp/bin/python make_dataset.py
../.venv-exp/bin/python run_exp1.py --llm http://127.0.0.1:8080 --concurrency 4 --no-think
../.venv-exp/bin/python rescore_compare.py
../.venv-exp/bin/python run_hint_variants.py --concurrency 4          # EXP-1b
llama-bench -m ../models/Qwen3.5-9B-Q4_K_M.gguf -p 512,2048 -n 128 -r 3 -o json > results/exp2_llama_bench.json
../.venv-exp/bin/python bench_serving.py --levels 1,4,8 --configs doc-first:cache,doc-first:nocache --per-worker 2
../.venv-exp/bin/python bench_serving.py --levels 1 --configs instr-first:cache --per-worker 2 --out results/exp2_instr_first.json
../.venv-exp/bin/python bench_serving.py --levels 1 --configs doc-first:cache --per-worker 2 --extract-max-tokens 512 --out results/exp2_json512.json
```

`run_all.sh` chains the same steps and records the environment. Notes on the recorded run:

- The main EXP-2 run was stopped after five levels to save battery; the no-cache level at 8 concurrent was never run. Its per-level summaries are in `results/exp2_stdout.txt`.
- The FAKE arm of EXP-1 seeded its surrogates with Python's per-process `hash()`, so the recorded fake values cannot be regenerated exactly. The script now uses `zlib.crc32`, so new runs repeat each other but not the recorded run.
- `results/exp2_v1_truncated_json_stdout.txt` is the first EXP-2 attempt, abandoned because its extract budget truncated every answer.

## Environment of the recorded run (2026-10-25)

Apple M4 Max (14-core CPU, 32-core GPU, 410 GB/s), 36 GB RAM, macOS 26.7.1, **on battery in Low
Power mode** — speeds are a conservative floor. llama.cpp build 11669 (Metal), Qwen3.5-9B Q4_K_M
GGUF, GLiNER 0.2.29 on CPU, PyTorch 2.14.1, transformers 5.16.1.

All names, organisations, accounts and identifiers in the data set are fictitious.
