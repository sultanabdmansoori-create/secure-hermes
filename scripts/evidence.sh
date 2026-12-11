#!/usr/bin/env bash
# Regenerate the evaluation evidence of docs/EVALUATION.md §0 on the current build, in sequence
# so latency numbers are not contended. Needs the keys in .env and the stack running (make up).
#
#   scripts/evidence.sh            (or: make evidence)        about 1 h 30 min; about US$3 of Foundry calls, plus Core42
#   SKIP_LOAD=1 scripts/evidence.sh                            without the 30-minute load test
#
# Outputs go to results/<name>-<date>/ and results/{stress,e2e-artifacts}/<timestamp>.json; the
# log of every step to results/evidence-<date>.log.
set -uo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
D=$(date +%Y-%m-%d)
LOG=results/evidence-$D.log
curl -sf http://127.0.0.1:8080/api/health >/dev/null || { echo "start the stack first: make up"; exit 1; }
# Each step's output goes to the log with this machine's paths removed (a library warning prints them).
step() {
  echo "=== $(date '+%H:%M:%S') $*" | tee -a "$LOG"
  "$@" 2>&1 | sed -e "s#$PWD#.#g" -e "s#$HOME#~#g" >> "$LOG"
  echo "=== exit ${PIPESTATUS[0]} $(date '+%H:%M:%S')" | tee -a "$LOG"
}
: > "$LOG"
step scripts/clean_room.sh
step $PY -m pytest -m live -q
SH_NER=off $PY -m pytest -q --cov --cov-report=term 2>&1 | sed "s#$PWD#.#g" > "results/coverage-$D.txt"; tail -3 "results/coverage-$D.txt" | tee -a "$LOG"
step $PY scripts/evaluate_levels.py --out "results/levels-$D"
step $PY scripts/evaluate_precision.py --out "results/precision-$D"
step $PY scripts/evaluate.py --concurrency 4 --out "results/eval-$D-final"
step $PY scripts/evaluate.py --data results/heldout/heldout_seed20261108.jsonl --out "results/eval-$D-heldout"
[ -f results/heldout/heldout_seed20261110.jsonl ] || \
  step $PY experiments/make_dataset.py --seed 20261110 --out results/heldout/heldout_seed20261110.jsonl
step $PY scripts/evaluate.py --data results/heldout/heldout_seed20261110.jsonl --out "results/eval-$D-heldout-new"
step $PY scripts/evaluate_attachments.py --per-lang 24 --concurrency 4 --out "results/attachments-$D"
step $PY scripts/stress.py --concurrency 1
step $PY scripts/stress.py --concurrency 4 --repeat 3
step $PY scripts/e2e_artifacts.py --concurrency 1
step $PY scripts/e2e_artifacts.py --concurrency 3 --skip inline-image
if [ -z "${SKIP_LOAD:-}" ]; then
  step $PY scripts/loadtest.py --sessions 20 --rate 1 --minutes 30 --out "results/load-$D" \
       --pid "$(lsof -ti tcp:8787 -sTCP:LISTEN | head -1)"
fi
# Last, so its attacks cannot trip the kill switch under the measurements above.
step $PY scripts/adversarial.py
echo "=== done $(date '+%H:%M:%S'); see $LOG" | tee -a "$LOG"
