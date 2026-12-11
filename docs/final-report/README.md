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

The report of the Initial Implementation (12 November 2026) is in `docs/initial-implementation/`.
