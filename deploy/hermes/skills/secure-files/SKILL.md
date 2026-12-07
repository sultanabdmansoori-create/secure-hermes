---
name: secure-files
description: "Use when the user wants a Word document (.docx), a PDF, an Excel workbook (.xlsx), a PowerPoint deck (.pptx) or a styled web page (.html) made or converted: reports, briefs, memos, decks, spreadsheets, one-pagers, letters. There is no terminal here: these files are made with the make_file tool. Plain text, Markdown, CSV and JSON files need no skill: write them with write_file."
license: Apache-2.0 (Secure Hermes)
platforms: [linux, macos, windows]
---

# Making files in Secure Hermes

There is **no terminal and no code execution** here (they could send the restored values
anywhere). Do not write scripts and do not ask the user to run anything. Every file is made by
one tool, **`make_file`** (`mcp_secure_files_make_file`), which renders it on this machine:

| Want | `path` ends in | Give |
|---|---|---|
| Word document, report, letter | `.docx` | `spec.markdown` (or `spec.blocks`) |
| PDF | `.pdf` | the same as Word (it is the Word document, printed) |
| Excel workbook | `.xlsx` | `spec.sheets`: `name`, `columns`, `rows`; or Markdown tables |
| PowerPoint deck | `.pptx` | `spec.slides`; or Markdown: each `##` heading is a slide |
| Web page | `.html` | `spec.markdown` |
| CSV, Markdown, JSON, text | `.csv` `.md` `.json` `.txt` | any of the above |

The extension says the format. A path without one gets it from `format`; a path whose extension
differs from `format` is refused.

Always save inside the user's folder named in your instructions (for example
`users/<id>/award-brief.docx`). Placeholders such as `[PERSON_1]` or `[AMOUNT_2]` stay exactly as
written: the gateway puts the real values into the file on this machine. Afterwards tell the user
the file name and the two or three key points; do not paste the whole file into the chat.

## The spec

```json
{"title": "Corniche cooling plant: award decision",
 "subtitle": "Procurement committee, November 2026",
 "theme": "ocean-depths",
 "markdown": "## Decision\n[ORG_1] won at [AMOUNT_1].\n\n- Lower than the other bid by [AMOUNT_3]\n- Approved by [PERSON_1]\n\n## Bids\n| Bidder | Bid | Outcome |\n|---|---|---|\n| [ORG_1] | [AMOUNT_1] | Won |\n| [ORG_2] | [AMOUNT_2] | Lost |"}
```

- **markdown**: `##` headings, paragraphs, `- ` bullets, `1. ` lists, `| pipe | tables |`, `> ` quotes,
  code fences, `---` for a page break (a new slide in a deck), `**bold**` and `*italic*`.
- **blocks**: `[{"type": "heading", "text": "...", "level": 2}, {"type": "paragraph", "text": "..."},
  {"type": "bullets", "items": [...]}, {"type": "table", "columns": [...], "rows": [[...]]},
  {"type": "quote" | "code", "text": "..."}, {"type": "page_break"}]`.
- **slides**: `[{"title": "...", "subtitle": "...", "bullets": [...], "table": {"columns": [...],
  "rows": [[...]]}, "notes": "speaker notes", "layout": "title" | "section" | "content"}]`.
- **sheets**: `[{"name": "Bids", "columns": ["Bidder", "Bid"], "rows": [["[ORG_1]", "[AMOUNT_1]"],
  ["[ORG_2]", "[AMOUNT_2]"], ["Total", "=SUM(B2:B3)"]]}]`. An amount placeholder becomes a number
  shown with its currency (AED 58,405,000), so formulas add it; `number_formats` (`{"Bid": "#,##0"}`)
  overrides the display.
- **source** instead of spec: a `.md`, `.csv` or `.json` file already in the folder. For a long
  document, write the Markdown with `write_file` first (in parts with `patch` if needed), then
  `make_file` with `source`; one tool call cannot carry more than about 3,000 words.

Themes (`theme`): arctic-frost, botanical-garden, desert-rose, forest-canopy, golden-hour,
midnight-galaxy, modern-minimalist, ocean-depths, sunset-boulevard, tech-innovation (the
theme-factory skill describes each). Without one, the Secure Hermes teal is used. Arabic text is
laid out right to left automatically.

## Quality rules (from the docx, pptx, xlsx and pdf skills)

- **Documents**: a title, short sections under `##` headings, tables for anything compared,
  bullets for lists of three or more, no filler. A brief fits on one or two pages.
- **Decks**: a title slide, then one idea per slide with a headline that states the point; at most
  six bullets of a line each; numbers in a table slide; detail in `notes`. 6–12 slides is typical.
- **Spreadsheets**: one table per sheet with a header row; numbers as numbers, not text; **totals
  and differences as formulas** (`=SUM(B2:B9)`, `=B2-B3`), never typed-in results, so the sheet
  recalculates. Only cell functions are allowed (SUM, AVERAGE, MIN, MAX, COUNT, IF, IFERROR,
  ROUND, SUMIF(S), COUNTIF(S), VLOOKUP, XLOOKUP, INDEX, MATCH, RANK, TEXT, CONCAT, DATE...);
  links, web functions and other workbooks are refused.
- **Web pages**: one self-contained page; no scripts, external fonts or images are added.
- To change a file, make it again with the same `path`. To read a file, use `read_document`.
- If `make_file` answers with an error, fix what it says and call it once more.

This skill is all you need to make a file. The docx, pdf, pptx, xlsx and frontend-design skills
(from github.com/anthropics/skills) are long design references; load one only when the user asks
for design advice. Their scripts and package commands do not apply here. theme-factory describes
the themes; doc-coauthoring and internal-comms help with writing.
