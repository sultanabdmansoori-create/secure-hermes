#!/bin/bash
# The implementation report as Word and PDF files in docs/final-report/.
#
#   docs/final-report/build/build.sh
#
# Two passes: the first finds the page each heading starts on, the second writes those numbers
# into the contents list. Needs the project's .venv (python-docx), soffice and pdftotext.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../.." && pwd)
PY="$REPO/.venv/bin/python"
OUT=$(mktemp -d)
NAME=Secure_Hermes_Final_Report
for pass in 1 2; do
  "$PY" "$HERE/build_report.py" "$REPO" "$OUT/$NAME.docx" "$OUT/pages.json"
  soffice --headless --convert-to pdf --outdir "$OUT" "$OUT/$NAME.docx" >/dev/null 2>&1
  "$PY" "$HERE/pages.py" "$OUT/$NAME.pdf" "$OUT/pages.json" > "$OUT/layout.txt"
done
cat "$OUT/layout.txt"
cp "$OUT/$NAME.docx" "$OUT/$NAME.pdf" "$REPO/docs/final-report/"
