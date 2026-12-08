#!/usr/bin/env bash
# Reproducibility check (`make clean-room`): copy the repository's files (what git tracks, plus new
# files not ignored; never .env, var/, .venv or caches) into an empty folder, then run the README's
# own steps there: `make setup` (pinned dependencies, a fresh .env with random local keys), then
# `make check` (lint, types and the offline tests). No provider keys are needed. The log, with local paths
# replaced, goes to results/clean-room-<date>.log.
set -euo pipefail
cd "$(dirname "$0")/.."
D=$(date +%Y-%m-%d)
LOG="$PWD/results/clean-room-$D.log"
DIR=$(mktemp -d -t sh-clean-room)
trap 'rm -rf "$DIR"' EXIT
{
  echo "=== $(date '+%F %T') clean copy of $(git rev-parse --short HEAD) (plus uncommitted changes)"
  git ls-files -co --exclude-standard -z | xargs -0 tar -cf - | tar -xf - -C "$DIR"
  cd "$DIR"
  for f in .env var .venv; do [ -e "$f" ] && { echo "unexpected $f in the copy"; exit 1; }; done
  echo "copied $(find . -type f | wc -l | tr -d ' ') files; no .env, var/ or .venv"
  echo "=== $(date '+%T') make setup"
  make setup
  echo "=== $(date '+%T') make check"
  make check
  echo "=== $(date '+%F %T') clean-room check passed"
} 2>&1 | sed -e "s#$DIR#<clean-room>#g" -e "s#$HOME#~#g" | tee "$LOG"
