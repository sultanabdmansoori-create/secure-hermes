# The implementation report

The brief requires the author to write the implementation report without LLMs or other AI
writing tools. So no script in this repository builds it and no file here drafts it. The author's
report is saved in this folder as `Secure_Hermes_Final_Report.pdf` (and `.docx` if there is one);
`make submission` copies it into `02_Implementation_Report/` of the submission folder.

Where the facts for each required section are (brief §6.1). These are pointers, not text for the
report:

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

## What is prepared for the author

Nothing here is text for the report.

| File | What it is |
|---|---|
| `Report_Template_headings_only.docx` | A Word file with the nine section headings of the brief (§6.1) and three empty appendix headings. Every body is empty |
| `material/targets.csv` | The table of `docs/EVALUATION.md` §0 as a spreadsheet: each target of the proposal, the measured result, its status and where the evidence is. Copied by a script, not rewritten |
| `material/figures/` | Thirteen pictures (1920 x 1080) that can go in the report or its appendices, each a frame of the demo film without its caption: the request path and what each model receives, the deployment, a workflow with its status line, the masked payload, the files the agent wrote, a Secret turn, the readiness probe, invalid input and overload, the attack battery, recovery and rollback, tests and CI, the results against the targets, and what changed since the Initial Implementation. They were drawn by the demo's scripts (`demo/`), which were written with Claude Code; a report that uses them should say so. The final architecture diagram itself is `docs/diagrams/architecture.png` |

What the brief asks each section to contain (its words, §6.1): 1 "Project objective, the deployed
solution, main outcomes against targets"; 2 "Implemented requirements, deviations and
justifications, response to Initial Implementation feedback"; 3 "Final diagram, component
responsibilities, integration"; 4 "Technologies, algorithms, APIs, models, databases, key
engineering decisions"; 5 "Method, unit, integration, end-to-end and failure-case results,
performance and model metrics against targets"; 6 "Environment, configuration, deployment steps,
monitoring, logging, rollback and recovery"; 7 "Tools used, purpose, how generated code was
validated"; 8 "Known issues, missing functionality, technical trade-offs"; 9 "Responsibilities and
evidence of your own work".

**Length.** The brief gives two limits: "must not exceed 6–8 pages" for the main body (§6) and
"about 10–15 pages, excluding appendices" (§6.1). A main body of at most 8 pages with everything
else in labelled appendices satisfies both readings of the stricter one; the instructor can say
which applies.

**When the report is written:** save it here as `Secure_Hermes_Final_Report.pdf` (and `.docx`),
run `make submission`, and upload `submission/Secure-Hermes-Final.zip`.

The report of the Initial Implementation (12 November 2026) is in `docs/initial-implementation/`.
