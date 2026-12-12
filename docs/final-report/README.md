# The implementation report

| File | What it is |
|---|---|
| `Secure_Hermes_Final_Report.pdf` | The final implementation report: a cover page, a main body of eight pages in the nine sections of the brief (§6.1), and appendices A to H |
| `Secure_Hermes_Final_Report.docx` | The same report as a Word file |
| `build/` | The script that makes both files: `build/build.sh` (needs the project's `.venv`, LibreOffice and `pdftotext`; the fonts are Charter, Avenir Next and Menlo, which macOS has) |
| `material/targets.csv` | The table of `docs/EVALUATION.md` §0 as a spreadsheet: each target of the proposal, the measured result, its status and where the evidence is. Appendix A is read from it |
| `material/figures/` | Thirteen pictures (1920 x 1080), each a frame of the demo film without its caption. Appendix F uses ten of them |

`make submission` copies the PDF and the Word file into `02_Implementation_Report/` of the
submission folder.

## How the report is made

The text of sections 1 to 9 is in `build/build_report.py`. The appendix tables are not typed
there: the script reads them from `docs/TRACEABILITY.md`, `docs/EVALUATION.md`,
`docs/SUBMISSION.md`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md` and the README, so an appendix
cannot say something those documents do not. `build/build.sh` writes the Word file, converts it
to PDF, reads the page each heading starts on, and builds again with those numbers in the
contents list. It prints the page count and fails nothing: check that the main body is still
eight pages after a change.

```bash
docs/final-report/build/build.sh
```

`docs/AI_USAGE.md` says which tools wrote the report and how it was checked.

## Where each section's evidence is

| Section of the report | Where the evidence is |
|---|---|
| 1. Executive summary | `README.md` "Results at a glance"; `docs/EVALUATION.md` §0 |
| 2. Proposal alignment and response to feedback | `docs/TRACEABILITY.md` §0, §0b and §1 to §12; `docs/SUBMISSION.md` "Not implemented or not met, with impact" |
| 3. System architecture | `docs/diagrams/architecture.png`; `docs/ARCHITECTURE.md` |
| 4. Implementation details | `docs/ARCHITECTURE.md` "Code map"; `docs/DECISIONS.md`; `docs/API.md`; `config/models.json`, `config/policy.json` |
| 5. Testing and evaluation | `docs/EVALUATION.md` §0 (targets), §1 (tests), §4 (load and resource use), §6b (attacks), §7c (the frozen set), §8 (limits) |
| 6. Deployment and operations | `README.md` "Install and configure", "Run it", "Failure behaviour", "Monitoring and audit export", "Releases, rollback and backups"; `docs/EVALUATION.md` §7d and §7f |
| 7. AI-assisted development | `docs/AI_USAGE.md` §2 |
| 8. Limitations and future work | `docs/SUBMISSION.md` (the criteria table's last column and the table after it); `docs/EVALUATION.md` §8 |
| 9. Individual contributions | `docs/AI_USAGE.md` §1 and §3 |

**Length.** The brief gives two limits: "must not exceed 6–8 pages" for the main body (§6) and
"about 10–15 pages, excluding appendices" (§6.1). The main body is eight pages, which satisfies
the stricter one; everything else is in labelled appendices.

**The response to feedback.** Section 2 and Appendix B answer the ten weaknesses the Initial
Implementation's report listed and the findings of the independent reviews. The instructor's
comments on the Initial Implementation are not in the repository and are not quoted.

The report of the Initial Implementation (12 November 2026) is in `docs/initial-implementation/`.
