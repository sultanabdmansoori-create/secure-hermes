#!/usr/bin/env bash
# Build docs/Secure_Hermes_Implementation_Report.docx from the Markdown sources (needs pandoc):
# the report, then the traceability matrix and the contribution and AI-usage declaration as
# appendices. Also exports a PDF when LibreOffice is installed.
#
#   scripts/build_report.sh     (or: make report)
set -euo pipefail
cd "$(dirname "$0")/../docs"
command -v pandoc >/dev/null || { echo "pandoc is required (brew install pandoc / apt install pandoc)"; exit 1; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
appendix() {  # title, file: demote the file's own headings by one level under an appendix heading
  printf '\n# %s\n\n' "$1"
  sed -e '1{/^# /d;}' -e 's/^## /### /' "$2" | sed -e 's/^# /## /'
}
{
  cat IMPLEMENTATION_REPORT.md
  appendix "Appendix A. Proposal-to-implementation traceability matrix" TRACEABILITY.md
  appendix "Appendix B. Contribution and AI-usage declaration" AI_USAGE.md
} > "$tmp/joined.md"
PY=../.venv/bin/python
$PY ../scripts/report_style.py widths "$tmp/joined.md" "$tmp/report.md"   # columns sized by content
$PY ../scripts/report_style.py reference "$tmp/reference.docx"            # 2 cm margins, 10.5 pt text, 9 pt tables
pandoc "$tmp/report.md" --from markdown-auto_identifiers+gfm_auto_identifiers --resource-path=. \
  --reference-doc="$tmp/reference.docx" -o Secure_Hermes_Implementation_Report.docx
echo "wrote docs/Secure_Hermes_Implementation_Report.docx"
if command -v soffice >/dev/null; then
  soffice --headless --convert-to pdf --outdir . Secure_Hermes_Implementation_Report.docx >/dev/null 2>&1 \
    && echo "wrote docs/Secure_Hermes_Implementation_Report.pdf"
fi
