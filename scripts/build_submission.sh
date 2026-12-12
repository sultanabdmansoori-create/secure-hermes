#!/usr/bin/env bash
# Assemble the submission folder for the Final Implementation and Deployment deliverable. The
# folders are numbered as the brief numbers the required package (§6):
#
#   1 source repository (with its Git history)   5 README and setup instructions
#   2 implementation report                      6 testing and evaluation evidence
#   3 final architecture diagram                 7 demo recording
#   4 proposal-to-implementation matrix          8 contribution and AI-usage declaration
#
#   scripts/build_submission.sh          (or: make submission)   → submission/Secure-Hermes-Final/ and .zip
#
# Needs pandoc and LibreOffice (soffice). The source is a clone of HEAD with its .git folder:
# committed files only, so .env, var/ and local caches can never be in it. Commit before building.
#
# Two things are the author's own and are never generated here:
#   - the implementation report. The brief requires the author to write it without AI tools, so
#     this script only copies docs/final-report/* (a PDF, and a .docx if there is one);
#   - the demo recording, kept if it is already in the folder (07_Demo/).
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD
PY=$ROOT/.venv/bin/python
for tool in pandoc soffice git zip; do command -v $tool >/dev/null || { echo "$tool is required"; exit 1; }; done
[ -z "$(git status --porcelain -- secure_hermes config deploy tests scripts docs README.md Makefile Dockerfile)" ] \
  || echo "warning: uncommitted changes are NOT in the source clone (it is built from HEAD)"

SHA=$(git rev-parse --short HEAD)
NAME=Secure-Hermes-Final
OUT=$ROOT/submission/$NAME
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
# Keep a demo recording already placed in the folder: everything else is rebuilt from scratch.
mkdir -p "$tmp/video"
find "$OUT/07_Demo" -maxdepth 1 -type f \( -iname '*.mp4' -o -iname '*.mov' -o -iname '*.m4v' \
  -o -iname '*.mkv' -o -iname '*.webm' -o -iname '*.srt' \) -exec mv {} "$tmp/video/" \; 2>/dev/null || true
rm -rf "$OUT" "$ROOT/submission/$NAME.zip"
mkdir -p "$OUT"/{01_Source_Repository,02_Implementation_Report,03_Final_Architecture_Diagram,06_Testing_and_Evaluation,07_Demo,09_Reference}
mv "$tmp/video/"* "$OUT/07_Demo/" 2>/dev/null || true
FOOT="Secure Hermes · Sultan Almansoori · MBZUAI, AI in Production · Final Implementation and Deployment · commit $SHA"
"$PY" scripts/report_style.py reference "$tmp/reference.docx" "$FOOT"
"$PY" scripts/report_style.py reference "$tmp/reference-wide.docx" --landscape "$FOOT"

pdf() {  # source.md, output path under the folder (no extension), "wide" for a landscape page
  local src=$1 name=$2 ref=reference base
  [ "${3:-}" = wide ] && ref=reference-wide
  base=$(basename "$name")
  "$PY" scripts/report_style.py diagrams "$src" "$tmp/d.md"
  "$PY" scripts/report_style.py widths "$tmp/d.md" "$tmp/w.md"
  (cd "$(dirname "$src")" && pandoc "$tmp/w.md" --from markdown-auto_identifiers+gfm_auto_identifiers \
     --resource-path=".:$ROOT:$ROOT/docs" --reference-doc="$tmp/$ref.docx" -o "$tmp/$base.docx")
  soffice --headless --convert-to pdf --outdir "$tmp" "$tmp/$base.docx" >/dev/null 2>&1
  mv "$tmp/$base.pdf" "$OUT/$name.pdf"
}

# 1. Source repository with its history: a clone of HEAD as branch main, no remotes, no other branches.
git clone -q --no-hardlinks "$ROOT" "$tmp/secure-hermes"
git -C "$tmp/secure-hermes" checkout -q -B main "$SHA"
git -C "$tmp/secure-hermes" remote remove origin
git -C "$tmp/secure-hermes" for-each-ref --format='%(refname)' refs/heads refs/tags \
  | { grep -v '^refs/heads/main$' || true; } | while read -r ref; do git -C "$tmp/secure-hermes" update-ref -d "$ref"; done
git -C "$tmp/secure-hermes" reflog expire --expire=now --all
git -C "$tmp/secure-hermes" gc -q --prune=now
(cd "$tmp" && zip -qr "$OUT/01_Source_Repository/secure-hermes-$SHA-with-git-history.zip" secure-hermes)
cat > "$OUT/01_Source_Repository/REPOSITORY.txt" <<TXT
Repository: https://github.com/sultanabdmansoori-create/secure-hermes
Branch: main
Commit: $(git rev-parse HEAD)
Commit date: $(git log -1 --format=%cd --date=iso)
Commits: $(git rev-list --count HEAD)

secure-hermes-$SHA-with-git-history.zip is a clone of that commit with its .git folder
(git log, git show and git blame work in it). Start with README.md; docs/SUBMISSION.md maps
every required artifact and every requirement of the brief to its file.
TXT

# 2. The implementation report: the author's own files, copied as they are.
if ls "$ROOT"/docs/final-report/*.pdf >/dev/null 2>&1; then
  cp "$ROOT"/docs/final-report/*.pdf "$OUT/02_Implementation_Report/"
  for f in "$ROOT"/docs/final-report/*.docx; do  # the report's Word file, never the empty template
    case "$f" in *Report_Template_headings_only.docx | *'*.docx') ;; *) cp "$f" "$OUT/02_Implementation_Report/" ;; esac
  done
else
  cat > "$OUT/02_Implementation_Report/PUT_THE_REPORT_HERE.txt" <<TXT
The implementation report is written by the author (the brief does not allow AI tools for any
part of it). Save it as docs/final-report/Secure_Hermes_Final_Report.pdf (and .docx), then run
make submission again. Structure: brief §6.1, nine sections; the main body within the page limit,
everything else in labelled appendices. docs/final-report/ has a Word file with the headings only
and a material/ folder (figures, the table of targets and results).
TXT
  echo "note: no report in docs/final-report/ yet; a placeholder was written"
fi

# 3 to 6 and 8: the repository's documents as PDF.
pdf docs/SUBMISSION.md 00_Submission_Index
cp docs/diagrams/architecture.png docs/diagrams/architecture.svg "$OUT/03_Final_Architecture_Diagram/"
cp docs/diagrams/components.png docs/diagrams/state-machine.png docs/diagrams/sequence.png "$OUT/03_Final_Architecture_Diagram/"
pdf docs/ARCHITECTURE.md 03_Final_Architecture_Diagram/Architecture_As_Deployed wide
pdf docs/TRACEABILITY.md 04_Proposal_to_Implementation_Matrix wide
pdf README.md 05_README_Setup_and_Usage
pdf docs/EVALUATION.md 06_Testing_and_Evaluation/Testing_and_Evaluation_Evidence wide
cat > "$OUT/06_Testing_and_Evaluation/RAW_RESULTS.txt" <<TXT
Every number in Testing_and_Evaluation_Evidence.pdf names its result file. The raw files (one
folder per run: summary.json, rows.jsonl, logs) are in results/ of the source repository; the
tests are in tests/ and the evaluation scripts in scripts/ (make evidence reruns them).
TXT
pdf docs/DEMO_SCRIPT.md 07_Demo/Demo_Script
pdf docs/AI_USAGE.md 08_Contribution_and_AI_Usage_Declaration
pdf docs/DECISIONS.md 09_Reference/Implementation_Decisions_ADR-6_to_ADR-41
pdf docs/API.md 09_Reference/API_Reference wide

if ! ls "$OUT/07_Demo/"*.* 2>/dev/null | grep -qiE '\.(mp4|mov|m4v|mkv|webm)$'; then
  cat > "$OUT/07_Demo/PUT_THE_RECORDING_HERE.txt" <<TXT
Place the demo recording in this folder, e.g. Secure_Hermes_Final_Demo.mp4, then run
make submission again: it keeps the recording and rebuilds the folder and its .zip around it.
Demo_Script.pdf lists what each scene shows.
TXT
  echo "note: no demo recording in 07_Demo/ yet; a placeholder was written"
fi
ARCH="$ROOT/../deliverables/Secure-Hermes-Architecture.pdf"
if [ -f "$ARCH" ]; then cp "$ARCH" "$OUT/09_Reference/Architecture_Document_Submitted_2026-10-25.pdf"
else echo "note: $ARCH not found; the architecture document is not in 09_Reference"; fi

(cd "$ROOT/submission" && zip -qr "$NAME.zip" "$NAME")
echo "built $OUT (commit $SHA)"
find "$OUT" -type f | sed "s|$ROOT/submission/||" | sort
