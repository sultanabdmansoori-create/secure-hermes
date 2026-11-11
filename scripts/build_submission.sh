#!/usr/bin/env bash
# Assemble the submission folder: every document as PDF (and the report as .docx), the diagrams,
# the source code at the current commit, and the architecture document it implements.
#
#   scripts/build_submission.sh          (or: make submission)   → submission/Secure-Hermes-Submission/ and .zip
#
# Needs pandoc and LibreOffice (soffice). The source zip is `git archive HEAD`: committed files
# only, so .env, var/ and local caches can never be in it. Commit before building.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD
PY=$ROOT/.venv/bin/python
for tool in pandoc soffice git; do command -v $tool >/dev/null || { echo "$tool is required"; exit 1; }; done
[ -z "$(git status --porcelain -- secure_hermes config deploy tests scripts docs README.md)" ] \
  || echo "warning: uncommitted changes are NOT in the source zip (it is built from HEAD)"

SHA=$(git rev-parse --short HEAD)
OUT=$ROOT/submission/Secure-Hermes-Submission
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
# Keep a demo recording already placed in the folder: everything else is rebuilt from scratch.
mkdir -p "$tmp/video"
find "$OUT/06_Demo_Video" -maxdepth 1 -type f \( -iname '*.mp4' -o -iname '*.mov' -o -iname '*.m4v' \
  -o -iname '*.mkv' -o -iname '*.webm' \) -exec mv {} "$tmp/video/" \; 2>/dev/null || true
rm -rf "$OUT" "$ROOT/submission/Secure-Hermes-Submission.zip"
mkdir -p "$OUT"/{02_Architecture,06_Demo_Video,09_Source_Code,10_Reference}
mv "$tmp/video/"* "$OUT/06_Demo_Video/" 2>/dev/null || true
"$PY" scripts/report_style.py reference "$tmp/reference.docx"

pdf() {  # source.md, output path under the folder (no extension)
  local src=$1 name=$2 base
  base=$(basename "$name")
  "$PY" scripts/report_style.py diagrams "$src" "$tmp/d.md"
  "$PY" scripts/report_style.py widths "$tmp/d.md" "$tmp/w.md"
  (cd "$(dirname "$src")" && pandoc "$tmp/w.md" --from markdown-auto_identifiers+gfm_auto_identifiers \
     --resource-path=".:$ROOT:$ROOT/docs" --reference-doc="$tmp/reference.docx" -o "$tmp/$base.docx")
  soffice --headless --convert-to pdf --outdir "$tmp" "$tmp/$base.docx" >/dev/null 2>&1
  mv "$tmp/$base.pdf" "$OUT/$name.pdf"
}

scripts/build_report.sh >/dev/null
cp docs/Secure_Hermes_Implementation_Report.pdf "$OUT/01_Implementation_Report.pdf"
cp docs/Secure_Hermes_Implementation_Report.docx "$OUT/01_Implementation_Report.docx"
pdf docs/SUBMISSION.md 00_Submission_Index
pdf docs/ARCHITECTURE.md 02_Architecture/Architecture_As_Built
cp docs/diagrams/*.png docs/diagrams/*.svg "$OUT/02_Architecture/"
pdf docs/TRACEABILITY.md 03_Traceability_Matrix
pdf README.md 04_README_Setup_and_Usage
pdf docs/EVALUATION.md 05_Testing_and_Evaluation
pdf docs/DEMO_SCRIPT.md 06_Demo_Video/Demo_Script
pdf docs/AI_USAGE.md 07_Contribution_and_AI_Usage
pdf docs/DECISIONS.md 08_Implementation_Decisions

git archive --format=zip --prefix="secure-hermes/" -o "$OUT/09_Source_Code/secure-hermes-$SHA.zip" HEAD
cat > "$OUT/09_Source_Code/REPOSITORY.txt" <<TXT
Repository: https://github.com/sultanabdmansoori-create/secure-hermes
Branch: main
Commit: $(git rev-parse HEAD)
Commit date: $(git log -1 --format=%cd --date=iso)

secure-hermes-$SHA.zip is \`git archive\` of that commit. Start with README.md;
docs/SUBMISSION.md maps every required artifact to its file.
TXT
if ! ls "$OUT/06_Demo_Video/"*.* 2>/dev/null | grep -qiE '\.(mp4|mov|m4v|mkv|webm)$'; then
  cat > "$OUT/06_Demo_Video/PUT_THE_RECORDING_HERE.txt" <<TXT
Place the demo recording (5-10 minutes) in this folder, e.g. Secure_Hermes_Demo.mp4, then run
make submission again: it keeps the recording and rebuilds the folder and its .zip around it.
Demo_Script.pdf is the shot list it follows.
TXT
fi
ARCH="$ROOT/../deliverables/Secure-Hermes-Architecture.pdf"
if [ -f "$ARCH" ]; then cp "$ARCH" "$OUT/10_Reference/Architecture_Document_Submitted_2026-10-25.pdf"
else echo "note: $ARCH not found; 10_Reference left empty"; fi

(cd "$ROOT/submission" && zip -qr Secure-Hermes-Submission.zip Secure-Hermes-Submission)
echo "built $OUT (commit $SHA)"
find "$OUT" -type f | sed "s|$ROOT/submission/||" | sort
