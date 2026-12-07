#!/usr/bin/env bash
# Install the Agent Skills that Hermes uses in Secure Hermes (ADR-35) into var/skills.
#
#   scripts/install_skills.sh        (or: make skills; make up runs it when var/skills is missing)
#
# * Eight of Anthropic's skills (https://github.com/anthropics/skills, Apache-2.0), at a pinned
#   commit: docx, pdf, pptx and xlsx (document rules), theme-factory (the palettes make_file
#   uses), frontend-design, doc-coauthoring and internal-comms. The others need code execution
#   or are developer tools. Each keeps its LICENSE.txt; THIRD_PARTY_NOTICES.md is copied too.
# * This repository's own skill, deploy/hermes/skills/secure-files.
#
# Secure Hermes gives the agent no terminal (§K), so each Anthropic SKILL.md gets a short note
# after its front matter: make files with make_file, read them with read_document, skip the
# scripts. The docx, pdf, pptx, xlsx and frontend-design skills also get a new one-line
# description (the original is kept in the note): theirs say "use this whenever a .pptx is
# involved", so the agent opened up to three of them (about 13,000 tokens) for a routine file,
# which make_file lays out itself; on a turn with a long attachment that crosses the 24,000-token
# input cap. Nothing else in those files is changed.
#
# scripts/up.sh points Hermes at var/skills (HERMES_BUNDLED_SKILLS), in place of the ~90 skills
# Hermes ships, which mostly assume a terminal, a browser or web access.
set -euo pipefail
cd "$(dirname "$0")/.."

REPO=https://github.com/anthropics/skills
COMMIT=c82f95bc9d46711013adb11f692bcd915f559ce0   # 4 Dec 2026
SKILLS="docx pdf pptx xlsx theme-factory frontend-design doc-coauthoring internal-comms"
CACHE=var/cache/anthropic-skills

if [ "$(git -C "$CACHE" rev-parse HEAD 2>/dev/null || true)" != "$COMMIT" ]; then
  echo "fetching $REPO at ${COMMIT:0:12}"
  rm -rf "$CACHE"
  mkdir -p "$CACHE"
  git -C "$CACHE" init -q
  git -C "$CACHE" fetch -q --depth 1 "$REPO" "$COMMIT"
  git -C "$CACHE" -c advice.detachedHead=false checkout -q FETCH_HEAD
fi

NOTE='> **Secure Hermes:** this agent has no terminal and runs no code, so the scripts and package
> commands below do not apply. Make Word, PDF, Excel, PowerPoint, HTML and CSV files with the
> `make_file` tool (see the `secure-files` skill), read files with `read_document`, and use this
> skill for its design and content rules. (Note added by Secure Hermes; the rest of this file is
> unchanged from anthropics/skills.)
'

reference() {  # the description of a long reference skill that make_file replaces for routine files
  printf 'description: "Long reference from Anthropic on %s. To make or convert such a file here, follow the secure-files skill (make_file) instead; open this skill only when the user asks for detailed %s advice."' "$1" "$2"
}

OUT=var/skills.new
rm -rf "$OUT"
mkdir -p "$OUT"
for s in $SKILLS; do
  cp -R "$CACHE/skills/$s" "$OUT/$s"
  case "$s" in
    docx) DESC=$(reference "Word documents (structure, styles, tracked changes)" "Word design or editing") ;;
    pdf) DESC=$(reference "PDF files (layout, forms, merging)" "PDF") ;;
    pptx) DESC=$(reference "PowerPoint decks (layouts, colour, typography)" "slide design") ;;
    xlsx) DESC=$(reference "Excel workbooks (formulas, formatting, financial models)" "spreadsheet modelling") ;;
    frontend-design) DESC=$(reference "visual design for web interfaces" "visual design") ;;
    *) DESC="" ;;
  esac
  ORIGINAL=$(sed -n 's/^description:[[:space:]]*//p' "$CACHE/skills/$s/SKILL.md" | head -1)
  EXTRA=""
  [ -n "$DESC" ] && EXTRA="> The description above was shortened by Secure Hermes; the original: ${ORIGINAL}"$'\n'
  # In the YAML front matter the description may be replaced; the note goes after its closing '---'.
  NOTE="$NOTE$EXTRA" DESC="$DESC" awk '
    BEGIN { n = 0 }
    n == 1 && /^description:/ && ENVIRON["DESC"] != "" { print ENVIRON["DESC"]; next }
    { print }
    /^---[[:space:]]*$/ && n < 2 { n++; if (n == 2) print "\n" ENVIRON["NOTE"] }
  ' "$CACHE/skills/$s/SKILL.md" > "$OUT/$s/SKILL.md"
done
cp -R deploy/hermes/skills/. "$OUT/"
cp "$CACHE/THIRD_PARTY_NOTICES.md" "$OUT/" 2>/dev/null || true
printf '%s %s\n' "$REPO" "$COMMIT" > "$OUT/SOURCE"
rm -rf var/skills
mv "$OUT" var/skills
echo "skills in var/skills: $(ls var/skills | grep -v -e SOURCE -e NOTICES | tr '\n' ' ')"
