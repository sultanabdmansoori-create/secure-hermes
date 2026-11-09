# Contribution and AI-usage declaration

> **Draft: to be completed by the team.** Sections 1 and 3 need each member's own words. Section
> 2 records how the AI coding agent was used in the session that built this implementation, so
> the team can check it against their own account.

## 1. Individual contributions

| Member | Responsibilities | Evidence (files, commits, experiments) |
|---|---|---|
| _name_ | _e.g. architecture document, ADR-1–5, §L experiments_ | _e.g. `experiments/`, architecture .docx_ |
| _name_ | | |

## 2. AI-assisted development tools used

| Tool | Used for | How the output was checked |
|---|---|---|
| Claude Code (Anthropic, model Claude Opus 5.5), desktop app | Reading the architecture document and the §L experiment code; probing the Core42 and Foundry APIs; writing the `secure_hermes` package and portal, tests, evaluation and load-test scripts, Dockerfile and docs from the architecture and the team's decisions (Core42 as the local lane, Azure Foundry as the cloud lane). At the user's direction the portal follows the AIN Agentic Platform's Assistant UI/UX (new code, AIN design tokens), Hermes produces output files itself, and the document service covers every attachment type (ADR-16, ADR-17, ADR-20). | See below |

How generated code was validated:

- **Tests first-class.** 216 offline tests cover each module and every failure branch. A property test checks streaming restoration against 400 random chunkings. 3 live tests hit the real services.
- **Measured, not assumed.** Before writing code, the API behaviour was probed live. Probing showed that GPT-6.1 refuses tools on Chat Completions, which led to the Responses API decision (ADR-7). Core42's JSON-schema and log-prob support was also confirmed.
- **Evaluation found real defects in generated code, which were fixed with regression tests:**
  1. Blanked tokens made the guard's NER rescan flag role titles on 96/96 items (ADR-12, calibration in `results/guard-calibration/`).
  2. The Arabic head-noun rule masked "which company" questions (Arabic comparison accuracy 5/12 → 12/12).
  3. The guard re-masked only one occurrence of a value.
  4. An amount regex captured a trailing comma.
  5. NER found a name in one message but missed it in another, so the guard caught leftovers in multi-turn conversations and tripped the kill switch. Found by the load-test pilot; values are now masked across the whole request.
  6. `sentencepiece`/`protobuf` were missing from the pinned dependencies, so the GLiNER tokenizer failed in a clean install. Found by the Docker build.
  7. The configuration path resolved inside site-packages when installed as a package. Found by running the container.
  8. All conversations of one Hermes runtime shared one gateway session, so after a Secret chat every new chat stayed local. Found by using the portal; sessions are now split per conversation (ADR-13).
  9. The classifier saw Hermes's own system prompt and rated a public question Secret (ADR-18).
  10. Model-proposed spans included ordinary words ("approved"), which garbled a request; spans are now checked for plausibility.
  11. Arabic PDFs with a visual-order text layer extracted reversed; such pages are now read by the vision model.
  12. LibreOffice failed on paths with spaces (profile URI not percent-encoded); Hermes's `-t` flag silently dropped MCP tools.
  13. An agent turn rewrote its own file until the tool limit: the model's earlier tool call came back with rank tags it never wrote and its computed value as a new token (ADR-22). Found by using the portal.
  14. Durations ("14-month delivery") were masked as dates, so the model could not weigh delivery times; proposed dates must now name a month, a year or a numeric day.
  15. The streaming restorer could cut inside a word or inside a complete `<calc:>` formula; found by the property test once it ran more cases.

  Each defect is described in `docs/EVALUATION.md`.
- **Test-expectation errors were also found and fixed in the tests, not the code.** One example is a hand-written Emirates ID with a wrong Luhn digit.

## 3. Understanding and ownership

_Each member: list the components you can explain and modify in the defence (e.g. the state
machine in `gateway.py`, the streaming restorer's hold-back rules in `restore.py`, the vault's
associated-data binding in `vault.py`)._
