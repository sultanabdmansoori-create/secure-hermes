# Contribution and AI-usage declaration

## 1. Individual contributions

This is a one-person project. Sultan Almansoori is the sole author of the proposal and the
architecture document (*Mask Locally, Reason Globally*, 25 Oct 2026) and the only committer to
this repository (`git log --format='%an' | sort -u`).

| Member | Responsibilities | Evidence |
|---|---|---|
| Sultan Almansoori | Problem framing, proposal and production architecture (§A–§L, ADR-1–5) | `deliverables/Secure-Hermes-Architecture.pdf` (outside the repository), the IEEE-style paper draft |
| | The §L validation experiments, EXP-1 and EXP-2, run on his laptop | `experiments/` (code, data, raw results), commit `8858856` |
| | Implementation direction and the decisions taken during the build: Core42 as the local lane and Azure Foundry as the cloud lane (ADR-6, ADR-7); the portal on the AIN Assistant UI/UX (ADR-16); attachments of every type (ADR-17); Hermes's own file tools for output files (ADR-20); showing the model's thinking (ADR-21); the direction-aware low-confidence rule (ADR-25) | `docs/DECISIONS.md` (rows marked "at the user's request" or "decided by the user"); this session's history |
| | Acceptance testing in the portal, which found the agent-loop failure of 2026-11-09 and led to the stress test and the files-in-and-out check | EVALUATION §5–§6; `results/stress/`, `results/e2e-artifacts/` |
| | Review of the AI-written code, tests and documents; the demo and the defence | This declaration; `docs/DEMO_SCRIPT.md` |

The code, tests, evaluation scripts and documents were written with an AI coding agent under
this direction (section 2). Section 3 lists, component by component, what the author can explain
and change in the defence.

## 2. AI-assisted development tools used

| Tool | Used for | How the output was checked |
|---|---|---|
| Claude Code (Anthropic), model Claude Opus 5.5, in the Claude desktop app | Reading the architecture document and the §L experiment code; probing the Core42 and Foundry APIs before design decisions; writing the `secure_hermes` package, the portal, the tests, the evaluation, stress, end-to-end and load scripts, the Docker files and the documentation; running the evaluations | Every item below |
| Claude Code sub-agent as an independent reviewer (2026-11-10) | Grading the repository against the course rubric without seeing the author's own assessment | Its findings were checked one by one; the real ones were fixed with regression tests (ADR-26, ADR-28) or corrected in the documents |

**How generated code was validated.**

- **Tests are written with the code, and regression tests are shown to fail first.** 292 offline
  tests and 3 live tests (EVALUATION §1). The regression tests for ADR-26 and ADR-27 were run
  against the code with the fix removed and failed there; the classifier-client tests failed
  before their fix (defect 26 below).
- **Measured, not assumed.** API behaviour was probed live before it was relied on: GPT-6.x
  refusing function tools on Chat Completions led to the Responses API (ADR-7); Core42's JSON
  schema and log-prob support was confirmed before the classifier design (ADR-6).
- **Real-model evaluations on every change of behaviour**: the 96-item EXP-1 set with an unmasked
  baseline, two held-out sets, 288 attachments, a 48-item level set, the 30-minute load test, the
  stress test through the portal and the Hermes agent, and the 22-format files-in-and-out check
  (EVALUATION §0).
- **Reproducibility checked from scratch:** a clean-room install from `requirements.lock` in an
  empty folder (lint and the full offline suite pass), a fresh pinned Hermes install
  (`scripts/install_hermes.sh`), and a CI workflow that repeats lint and tests on every push.
- **Static checks:** `ruff` with an explicit rule set (pyproject.toml) passes on the package,
  tests and scripts.

**Defects found in generated code, each fixed with a regression test** (details in EVALUATION.md):

1. Blanked tokens made the guard's NER rescan flag role titles on 96/96 items (ADR-12).
2. The Arabic head-noun rule masked "which company" questions (Arabic comparison accuracy 5/12 → 12/12).
3. The guard re-masked only one occurrence of a value.
4. An amount regex captured a trailing comma.
5. NER found a name in one message but not in another, so leftovers tripped the kill switch in multi-turn conversations (load-test pilot).
6. `sentencepiece`/`protobuf` were missing from the pinned dependencies (Docker build).
7. The configuration path resolved inside site-packages when installed as a package (container run).
8. All conversations of one Hermes runtime shared one gateway session (ADR-13).
9. The classifier saw Hermes's own system prompt and rated a public question Secret (ADR-18).
10. Model-proposed spans included ordinary words ("approved"), which garbled a request.
11. Arabic PDFs with a visual-order text layer extracted reversed.
12. LibreOffice failed on paths with spaces; Hermes's `-t` flag silently dropped MCP tools.
13. An agent turn rewrote its own file until the tool limit, because its earlier tool call came back with rank tags it never wrote (ADR-22).
14. Durations ("14-month delivery") were masked as dates.
15. The streaming restorer could cut inside a word or inside a `<calc:>` formula (property test).
16. Agent turns looped on their own masked words (a CSV header re-masked as names) and ended empty (ADR-23, the portal incident).
17. A value after a JSON `\n` escape in a tool result escaped every word boundary and could leave unmasked (ADR-23).
18. Bare amounts in an attached CSV left unmasked (ADR-24).
19. Hermes's auxiliary models (vision, compression) defaulted to OpenRouter and Nous instead of the gateway (ADR-24).
20. Hermes's file tools could read outside the workspace, and the document reader could open Secure Hermes's own files (ADR-24).
21. A digit match joined across a whole text tripped the kill switch with two false hits (ADR-24).
22. Arabic `<brand> لل<sector>` company names left unmasked (ADR-24).
23. The first version of the low-confidence rule counted an unchosen "S…" as Secret and kept 8 of 16 memos local (ADR-25).
24. Sessions were not bound to the client key; two chats with the same opening line shared a session; the agent's key could reset the kill switch (ADR-26, found by the independent review).
25. A turn the classifier refused (content filter) left its follow-up to be classified on the follow-up's words alone (ADR-27, found by the level evaluation).
26. An empty `choices` list or a wrongly shaped JSON answer from the classifier escaped its retry as `IndexError`/`TypeError` instead of failing closed (found by the new classifier-client tests).
27. There was no `.dockerignore`, so every image build sent `.env` and `var/` to the Docker daemon (the image never contained them).

Some test-side errors were fixed in the tests, not the code; for example a hand-written Emirates ID
with a wrong Luhn digit.

## 3. Understanding and ownership

What the author can explain and change in the defence, with where to look:

| Component | Files | Be ready to explain |
|---|---|---|
| Request state machine | `secure_hermes/gateway.py` (`prepare`, `execute`, `_guarded_payload`, `_authorise_tool`) | The states and their audit rows; when a turn goes local; the tool limit and the final call without tools; the kill switch |
| Sessions | `secure_hermes/sessions.py`, `app.py` | Key scoping, the chat-id marker and why it is removed before classification; the first-message fallback (ADR-13, ADR-26) |
| Detection and level | `secure_hermes/sanitizer/pipeline.py`, `rules.py`, `generic.py`, `local_model.py` | The detector union; rule floors; the classifier call and its log-prob distribution; escalation by direction (ADR-25); re-classification after a failure (ADR-27) |
| Masking and vault | `masking.py`, `vault.py` | Token creation, HMAC lookup, AES-GCM with the session id as associated data, rank tags, the echo memory (ADR-23) |
| Egress guard | `guard.py` | The two stages, what counts as severe, why the rescan has no vault access |
| Restoration | `restore.py` | The streaming hold-back rules, `[withheld]`, the safe `<calc:>` evaluator with money dimensions |
| Egress | `egress.py` | Responses vs Chat Completions, retries only before the first token, route fallback, the content-filter finish reason |
| Attachments | `attachments/` | Type sniffing, label reading, limits, the vision and Whisper paths, the MCP reader's path rules |
| Portal | `portal/app.py`, `portal/static/` | Why the browser never sees a key; how a turn's empty answer is explained; the chat id |
| Policy and audit | `policy.py`, `config/policy.json`, `audit.py`, `retention.py` | Level routing, tools per level, hot reload; the hash chain; what is purged and when |
| Evaluation | `scripts/evaluate*.py`, `scripts/stress.py`, `scripts/e2e_artifacts.py`, `scripts/loadtest.py` | What "leaked" means (gold values in the payload that left), the unmasked baseline, and the limits of synthetic templates |
