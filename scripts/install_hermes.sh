#!/usr/bin/env bash
# Install Hermes Agent at the exact commit Secure Hermes was built and tested against (ADR-13).
#
#   scripts/install_hermes.sh                 (or: make hermes-install)
#   HERMES_SRC=/path scripts/install_hermes.sh --no-launcher   # elsewhere, without touching ~/.local/bin
#
# Non-interactive. Dependencies come from Hermes's own uv.lock (hash-verified, `uv sync --frozen`),
# into <checkout>/venv, which is where Hermes's launcher expects them. An existing checkout is
# reused only if it is at the pinned commit.
set -euo pipefail

REPO=https://github.com/NousResearch/hermes-agent.git
COMMIT=52a368fa722f91337786739181eb653f779d4b86  # Hermes Agent v0.14.0 (tag v2026.5.16) + fixes to 2026-05-23
DEST="${HERMES_SRC:-$HOME/.hermes/hermes-agent}"
LAUNCHER=yes
[ "${1:-}" = "--no-launcher" ] && LAUNCHER=no

command -v git >/dev/null || { echo "git is required"; exit 1; }
command -v uv >/dev/null || { echo "uv is required: https://docs.astral.sh/uv/ (curl -LsSf https://astral.sh/uv/install.sh | sh)"; exit 1; }

if [ -d "$DEST/.git" ]; then
  have=$(git -C "$DEST" rev-parse HEAD)
  if [ "$have" != "$COMMIT" ]; then
    echo "Hermes at $DEST is at $(git -C "$DEST" describe --tags --always), not the pinned ${COMMIT:0:10}."
    echo "Secure Hermes was tested only against the pinned commit. To switch:  git -C \"$DEST\" checkout $COMMIT"
    exit 1
  fi
  echo "Hermes checkout at $DEST is at the pinned commit ${COMMIT:0:10}"
else
  echo "cloning Hermes Agent into $DEST"
  mkdir -p "$(dirname "$DEST")"
  git clone --quiet --filter=blob:none "$REPO" "$DEST"
  git -C "$DEST" -c advice.detachedHead=false checkout --quiet "$COMMIT"
fi

if [ -x "$DEST/venv/bin/hermes" ]; then
  echo "dependencies already installed in $DEST/venv"
else
  echo "installing Hermes's locked dependencies into $DEST/venv (1-5 minutes)"
  (cd "$DEST" && UV_PROJECT_ENVIRONMENT="$DEST/venv" uv sync --frozen --python 3.11 --extra all --quiet)
fi

if [ "$LAUNCHER" = yes ]; then
  mkdir -p "$HOME/.local/bin"
  if [ ! -e "$HOME/.local/bin/hermes" ]; then
    printf '#!/usr/bin/env bash\nunset PYTHONPATH\nunset PYTHONHOME\nexec "%s/venv/bin/hermes" "$@"\n' "$DEST" \
      > "$HOME/.local/bin/hermes"
    chmod +x "$HOME/.local/bin/hermes"
    echo "launcher written: ~/.local/bin/hermes (put ~/.local/bin on PATH)"
  fi
fi
"$DEST/venv/bin/hermes" --version
