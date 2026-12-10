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
| Claude Code sub-agent as an independent reviewer (2026-11-10 and 2026-11-12) | Grading the repository against the course rubric without seeing the author's own assessment | Its findings were checked one by one against the code; the real ones were fixed with regression tests (ADR-26, ADR-28, ADR-29, ADR-30) or corrected in the documents |
| ElevenLabs text-to-speech (a stock voice) and Playwright, run by Claude Code (2026-11-12) | The demo video: the narration is synthesized from a written script; the walkthrough was recorded automatically by a Playwright script driving the running portal against the real Core42 and Foundry endpoints; the terminal scenes replay the real captured output of `make check` and `make adversarial` on the final build (`demo/`) | Every narration clip was transcribed locally with Whisper and compared with the script; every screen shows the running system, a repository document or real captured output; the video's title card states all of this. The voice is not the author's and is not a clone of it |
| Claude Code sub-agents for two bounded features (2026-12-07) | The on-device Sovereign lane (ADR-33) and admission control, metrics and the SIEM export (ADR-34), each in its own git worktree with a written brief and file scope | Each branch's diff was read before merging; the merged build was linted, passed the whole offline suite, and the Sovereign turn was confirmed live as `local:device:qwen3.5-9b` in the scenario test |
| Open WebUI 0.13.5 (open source, unmodified) | The multi-user interface (ADR-32); Secure Hermes adds only three functions (`secure_hermes/webui/`: the pipe, the Sovereign filter and, since 9 Dec, the review action) and settings | `tests/test_webui.py`, `tests/test_webui_setup.py`, the scenario test's pipe family, and a check in the browser |
| Claude Code sub-agents for bounded edits (2026-11-12) | Documentation corrections the review listed (matrix statuses, report typos, paths in result files) and docstrings for public classes and functions | Each was given a file scope it could not leave; its diff was read, ruff (now enforcing docstrings) and the full test suite were run before it was kept |
| Claude Code sub-agents for four bounded features (2026-12-08 and 2026-12-09) | The frozen 1,000-request set and its runners; signed releases, encrypted backups and the 30-day purge of front-end history; the document sandbox and malware scan (sh-docs); the CI gate with the property and contract tests. Each worked in its own git worktree with a written brief and file scope | Each branch's diff was read before merging (merges `eac6b67`, `be5465c`, `f773915`, `b3ceb52`); the merged build was linted, type-checked and passed the whole offline suite; the CI gate's local run is `results/ci-gate-2026-12-09.log` |

**How generated code was validated.**

- **Tests are written with the code, and regression tests are shown to fail first.** 935 offline
  tests and 3 live tests on the 10 December build (EVALUATION §1), including Hypothesis property
  tests of masking and restoration and contract tests against OpenAI's Chat Completions schema. The regression tests for ADR-26, ADR-27 and ADR-32 were run
  against the code with the fix removed and failed there; the classifier-client tests failed
  before their fix (defect 26 below).
- **Measured, not assumed.** API behaviour was probed live before it was relied on: GPT-6.x
  refusing function tools on Chat Completions led to the Responses API (ADR-7); Core42's JSON
  schema and log-prob support was confirmed before the classifier design (ADR-6).
- **Real-model evaluations on every change of behaviour**: the 96-item EXP-1 set with an unmasked
  baseline, two held-out sets, 288 attachments, a 48-item level set, the 30-minute load test, the
  stress test through the portal and the Hermes agent, the 22-format files-in-and-out check, and
  an adversarial test that tries to break the gateway on purpose (EVALUATION §0, §6b).
- **Reproducibility checked from scratch:** `make clean-room` copies the repository into an
  empty folder and runs `make setup` and `make check` there (log in `results/`), a fresh pinned
  Hermes install (`scripts/install_hermes.sh`), and a CI workflow that repeats lint and tests on
  every push.
- **Static checks:** `ruff` with an explicit rule set (pyproject.toml), including docstrings on
  every public definition and a complexity limit, passes on the package, tests and scripts. Since
  9 December CI also runs mypy (clean on 59 files; four older modules are still exempt in
  pyproject.toml), Semgrep, gitleaks, a CVE scan of both lock files and a CycloneDX SBOM.

**Defects found in generated code, each fixed with a regression test unless the item says
otherwise** (details in EVALUATION.md):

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
28. The Hermes document reader loaded the whole `.env` (provider and operator keys) in a process Hermes starts, and called Core42 vision outside the gateway's audit; the portal also loaded the whole `.env` (ADR-29, found by the second independent review).
29. Image reading repeated the Core42 URL and key header instead of using the local-model client, so the "one class to swap" claim of ADR-6 was false (ADR-29).
30. A JSON body nested 50,000 deep returned 500 (`RecursionError`) (ADR-31, found by the adversarial test).
31. A lone surrogate (`\ud800`) in a message returned 500 (`UnicodeEncodeError`) (ADR-31).
32. `tool_calls` given as a string returned 500 (`AttributeError`) (ADR-31).
33. A 500,000-character request ran detection for the whole 8 s budget and then reached the local model uncapped (ADR-31).
34. An e-mail address in fullwidth letters reached the cloud model (ADR-31).
35. An e-mail address written `name [at] host [dot] ae` reached the cloud model (ADR-31).
36. A zero-width space inside an e-mail address left its first part unmasked; inside an Emirates ID, and phone numbers with brackets or dots, the rules missed the value and only GLiNER or the classifier caught it (ADR-31).
37. Files beyond ten per upload were dropped without a word (ADR-31).
38. The portal had no CSRF protection and no Content-Security-Policy, which the architecture asks for on I1 (ADR-31).
39. A user typing "[PERSON_1]" had it classified as a name; the guard then found that "value" inside the gateway's own tokens, and two such turns tripped the kill switch for every user (ADR-32, found by the scenario test).
40. Emirates IDs and phone numbers spelled out digit by digit, in English or Arabic, reached the cloud model (ADR-32).
41. A signed-in user who typed "[PERSON_1]" was told the server account's name, which only Hermes's system prompt held (ADR-32).
42. A signed-in user's document reader was refused outright, so an agent turn that read back its own file ended on the refusal (ADR-32).
43. "You" in "You are a helpful assistant" was masked as a person (found while building the on-device lane).
44. Forty sessions at once against the new cap of 32 in flight: eight were refused at once with 429 `SH_BUSY` instead of being served a second later (ADR-34, found by the adversarial test).
45. The classic page attached to a Chat answer a file that another chat had written in the same minute, because new files were matched by time alone (found by hand in the browser).
46. With the portal down, Open WebUI's pipe would have sent a user's unmasked text and the service key to whatever else listened on port 8080 (on the build laptop, another project's Caddy server on `*:8080`), and shown its HTML reply as an empty answer. The pipe now checks the portal's HMAC proof of the key first (ADR-32, found by hand while restarting the portal).
47. Open WebUI's receipt counted more masked values than an agent turn masked, because it added up the spans of every model call of an agent turn; the same value sent in three calls counted three times. It now counts distinct placeholders in what was sent (found by hand in the browser).
48. The assistant's avatar was an SVG, which Open WebUI refuses for model images, so the model showed a broken picture; it is now a PNG (found by hand in the browser).
49. A file `make_file` named itself (the path `report` saved as `report.pdf`, or `report.txt` asked to be a PDF) would not have been attached to the answer, because the portal attaches only files a write step of the turn names; and matching by stem instead would have attached another chat's `brief.csv` to a turn that wrote `brief.md`. The tool now adds a missing extension (which the portal matches) and refuses a conflicting one instead of renaming (ADR-35, found in review before the first run).
50. A restored amount ("AED 58,405,000") arrived in a spreadsheet as text, so `=SUM` over the bids gave 0: the model only ever sees `[AMOUNT_1]` and cannot type the number. Amounts with a currency are now stored as numbers shown with the currency (ADR-35, found while writing the secure-files skill).
51. The PDF fallback without LibreOffice warned about unshaped Arabic only when most of the text was Arabic; an English memo with an Arabic paragraph got no warning (found by the new renderer tests).
52. A LibreOffice conversion that overran its timeout killed only the Homebrew `soffice` launcher script, leaving LibreOffice running and holding its profile, so the next conversion waited too (the full suite timed out on one test while the machine was loaded). Conversions now run in their own process group, which is killed as a whole; the profile is kept across runs, guarded by a cross-process lock, and warmed when the tool starts (ADR-35).
53. With skills on, the agent opened up to three of Anthropic's long skills (pptx alone is about 7,500 tokens) to make one file, because Hermes's prompt says to err on the side of loading; one call reached 16,518 input tokens, so a turn with a long attachment would have been refused at the 24,000-token cap. Their descriptions now mark them as design references and the agent prompt says secure-files is enough (ADR-35, found by measuring the live run).
54. **Open WebUI dropped every attachment.** The pipe read a `files` list from the portal's upload answer, but the portal relays the gateway's `{"documents": [...]}`; the pipe's own test used a fake portal with the same wrong shape, so it passed. In the browser the agent answered "please upload the memo". The pipe now reads `documents`, shows a refused file's reason once (not "setup.exe: setup.exe: …"), and keeps reading the other files; the fake answers in the real shape, and a live scenario (`pipe-attachment`) sends a Word memo and a refused `.exe` through the pipe (found by hand in the browser).
55. An Arabic answer writes the dirham after the number ("68,598,000 درهم", sometimes in Arabic-Indic digits), which the amount reader of item 50 did not know, so an Arabic workbook kept the bids as text and its `=SUM` gave 0. Amounts with درهم, د.إ or "dirhams" after them, in either digit set, are now numbers, shown as `#,##0" درهم"` (found by hand in the browser).
56. **A CSV the agent wrote had broken rows.** The model writes `Ostrel Dredging,[AMOUNT_1]`; restored, the amount "AED 76,155,000" brought its commas, so one field became three. Two gateway tests had recorded that broken line as the expected output, and the files-in/out check counted rows, not fields. A `.csv` or `.tsv` written or patched through a tool is now restored field by field when a plain restore would change its fields, quoting what needs it (a patch's text is restored the same way, so it still matches the line); the model still gets its own call back unchanged, and the files-in/out check fails a row whose field count differs from the header (found by reading the run's saved files).
57. **The files-in/out runner saved the gateway key** in every result file, with its other arguments; three such files had been committed on this branch (never pushed). The key was replaced in `.env` (the old one now gets 401), so the copy in that commit opens nothing; the runner no longer writes it, the eight files were cleaned, and a test now fails on any key-shaped value, key-named field or home-directory path in `results/` (found by review of a result file).
58. The document reader's refusal of a path outside its folders listed those folders as absolute paths, so the server's home folder, which carries the account's name, went back to the agent. The gateway masked it before the cloud call (`[PERSON_1]`, `[LOC_n]` in the receipts), but the answer restored it for the user and the result file saved it. The refusal now names the folders relative to the project (`var/uploads`), or by their last name only (found by the new results test of item 57 on the next run).
59. `reportlab`, which makes a PDF when LibreOffice is absent, was a development dependency only, so the container (which has no LibreOffice and installs the runtime lock) could not make a PDF. It is now a runtime dependency, in `requirements-runtime.lock`, and a test fails if the renderer imports a library the runtime install lacks (found in review before release).
60. Ten Arabic dates in the frozen set's dry run had a one-letter proclitic written onto them ("و٢٩ مايو ٢٠٢٦", "and 29 May 2026"), so the date rules, which start at a word boundary, missed them. A date may now also start right after و, ب, ل or ف (`_START` in `sanitizer/rules.py`; `test_rules_find_values` in `tests/test_units.py`) (found by the frozen set's dry run).
61. Hypothesis found text in which one amount is detected in two spellings ("AED 58,405,000", a blank line, then "AED 58,405,000 AED 58,405,000": the amount rule read one number with the next paragraph's "AED"). Both spellings share one vault token, so the second came back in the first spelling, with the blank line in it. This is by design, not a defect: the vault keys a value by its normalised form, so one value keeps one token. Nothing was changed; the round-trip properties cover text where each value has one spelling, and the docstring of `tests/test_properties.py` says why (found by the property tests).
62. The first CVE scan of the locks found 33 advisories (2 high, 6 moderate, 25 low, none critical) in `cryptography` 48.0.1 and `filelock` 4.2.9. Both were upgraded (50.0.2 and 4.3.3), both lock files regenerated, and the scan then found none; `make audit-deps` fails CI on a critical or unrated finding (found by the new CI gate).
63. Semgrep read two log lines as credential leaks: "egress failed before first token" (the word "token") and the residual-risk line, which named the Secret level. Both were false positives: neither logged a credential or a key. Both were reworded ("before any output"; the exception type only), so `make sast` passes with no suppressions (found by the new CI gate).
64. mypy found 19 errors in the modules merged on 8–9 December: a worker's pipes used without a check for None, the egress proxy's parsed host and port used without one, and dictionaries in the release code without types. All were fixed in the merge (`b3ceb52`); four older modules (gateway, sanitizer.pipeline, portal.app, webui.pipe_secure_hermes) are still exempt in pyproject.toml (found by `make typecheck`).
65. Answers did not match OpenAI's Chat Completions schema: non-streamed answers lacked `refusal` and `logprobs`, and error bodies lacked `error.param`. All three are now sent as null, and `tests/test_contract.py` checks every answer shape (plain, local, tool call, each stream chunk, the usage chunk, errors) against a copy of the schema in `tests/schemas/` (found by the new contract tests).
66. In the frozen set's 20-item dry run, the classifier (Core42 `gpt-4o`) raised 4 of the 6 Open items to Confidential, three of them through the low-confidence rule (ADR-25) (`results/frozen-dryrun-20261208/levels/summary.json`). This is not fixed. An over-raised Open turn is masked although it needed no masking, which costs utility and latency, not privacy; The full level pass on the device classifier (9 Dec, EVALUATION §7c) confirms it: 132 of 248 Open requests were raised, 124 of them by ADR-25, whose threshold was calibrated on gpt-4o. The same pass found 21 of 145 Secret requests rated Confidential or Sensitive (19 from two templates), which would leave masked instead of staying local. Neither is fixed: the set is held out, and recalibration needs a development set (found by the frozen set's dry run and its full level pass).
67. The frozen set's span pass found 72 identifiers left in clear on the cloud lane: medical record numbers ("MR-8533425"), staff numbers ("EMP-57930") and passport-style numbers ("K1648055"). No rule covered them, and GLiNER and the local model caught only some (ID recall 71.8% against 100% for every type with a rule). A rule now masks prefixed identifiers, with ISO, IEC, RFC and CVE numbers excluded (`sanitizer/rules.py`; `test_rules_find_values`, `test_public_codes_are_not_identifiers` in `tests/test_units.py`). It was found on the held-out set, so the set no longer measures it independently (found by the frozen set's span pass).
68. The frozen set's end-to-end pass (held out) found 73 gold values in cloud payloads: the 68 identifiers of item 67, four Abu Dhabi localities that the strict profile's gazetteer does not list ("Al Falah", "Sweihan", "الختم" twice) and one Arabic company name of the form "<brand> لل<sector>" ("نقطة الأرز للتحليلات") that ADR-24's rule missed; and 14 Arabic names of which one part left. After item 67's rule, a post-hoc re-run of the 86 affected requests leaked 5 values. **Open:** the localities, the company name and the partial names are not fixed; listing the five leaked values would only fit the test set, so the fix needs a full gazetteer of UAE localities and a development set (found by the frozen set's end-to-end pass).
69. The 30-day availability alert fired three minutes after the observability stack first started: one probe missed during a gateway restart counted as 17% downtime "over 30 days". It now needs a day of probes before it can fire (found by running the stack live, EVALUATION §7d).
70. The trace-export alert could never fire: the rule asked for `otelcol_exporter_send_failed_spans_total`, but collector 0.130 exports `otelcol_exporter_send_failed_spans_{spans}_total`. The collector now exports names without the unit, and a test checks the setting (found by querying the live Prometheus).
71. Gateway and portal logs never reached Loki after the first minutes: on Docker Desktop the collector's view of the bind-mounted log files stayed stale for hours (27,937 bytes inside against 29,756 on the host), with a file and with a directory mount. The two processes now send their log records over OTLP (`logship.py`), and the collector mounts nothing from `var/` (found by counting lines in the live Loki).
72. Grafana's port: another program on the laptop listens on `*:3000`, and Docker still bound `127.0.0.1:3000`, which takes that program's loopback traffic for as long as it runs (about three minutes here). `SH_GRAFANA_PORT` sets the port and `make obs-up` refuses a taken 3000 (found when Grafana answered on the wrong port).
73. With a vision projector on the device, Sovereign turns still read images by OCR: the gateway gave the device lane a reader with no model, written when the device had no vision. They now use the device's vision; a test covers it (found while loading the projector).
74. The gateway image check first compared each model file with the name of its blob in the Hugging Face cache, taking the name for the SHA-256. Files stored with Xet are named by their Xet hash, so the three weight files read as failing. The check now hashes the content and compares it with the hash Hugging Face publishes at the pinned revision: 11 / 11 match (found on its first run against the built image, before any result was reported).
75. Two flaky tests. A LibreOffice timeout test failed in 3 of 5 runs of the full suite: macOS checks a newly written executable the first time it runs (0.4 to 1.2 s measured), which used up the test's 1 s timeout before its fake LibreOffice started, so the file it reads was never written. A test-side race, not a product defect: the fake script now runs once before the timed call. A second race in the same runs: the sandboxed-parser test built the same zip twice, and a second tick between the builds changed its timestamps and so its size (36,975 against 36,983 bytes); it now builds the zip once. After both fixes, three full runs passed (found by the full suite after the lock change).
76. Half of the Secret turns were not answered. Measured live with Core42 as the local lane, the local answer model (`gpt-5.1`) refused 2 of the level set's 12 Secret requests and its content filter rejected 4, which the gateway turned into 503s, failing closed: a Secret question got no answer half the time. The four are rejected by every Azure content filter tried (Core42 and Foundry). Local answers now come from Foundry's `gpt-5.6-sol` (8 / 12, no refusal, UAE North), and a filtered answer is answered on the device; through the gateway 12 / 12 (ADR-40, EVALUATION §7e; found by sending the level set's Secret requests through the running gateway).

Some test-side errors were fixed in the tests, not the code; for example a hand-written Emirates ID
with a wrong Luhn digit, and macOS `say` hanging while the files-in/out runner built its test
recording under load (it crashed one run before the first case; it is now killed and retried once).

The reviews also found documentation that claimed more than the code did, corrected in place:
the README said a tripped kill switch answers every turn locally (it reroutes Confidential+ turns
only); four matrix rows were marked Completed although their stated targets were not shown
(now Partial); and the report's page count and one denominator were wrong.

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
| Attachments | `attachments/` | Type sniffing, label reading, limits, the vision and Whisper paths, the MCP reader's path rules and why it posts files to the gateway instead of reading them itself (ADR-29) |
| Portal | `portal/app.py`, `portal/static/` | Why the browser never sees a key; how a turn's empty answer is explained; the chat id; the same-origin check and the CSP; why external links ask first |
| Offline mode | `offline.py`, `config.py`, `scripts/up.sh` | What is simulated and what is real; how it is labelled; why no evaluation uses it (ADR-30) |
| On-device local lane | `device_model.py`, `local_model.py`, `scripts/device_model.sh` | How classification, span detection and local answers reach llama.cpp; why answers may hold only two of the three slots; the 20 s timeout under the 8 s sanitize budget; the warm-up at start (ADR-36) |
| Strict profile and signed policy | `sanitizer/quasi.py`, `config/quasi_identifiers.json`, `policy.py`, `config/policy.sigs/` | What the strict profile masks; the residual-risk gate for Secret; tools capped by level; `ssh-keygen -Y` signatures, the two-person rule and why switching egress off needs none (ADR-37) |
| Documents, releases and backups | `attachments/isolation.py`, `worker.py`, `scanner.py`, `jobs.py`; `release.py`, `backup.py` | The sandboxed parse worker and its limits; clamd and its 25 MB stream cap; signed manifests and rollback; encrypted backups and the restore drill |
| Tracing, alerts and the egress proxy | `tracing.py`, `deploy/observability/`, `egress_proxy.py`, `docker-compose.yml` | Which attributes a span may carry; the alert rules; the CONNECT allowlist and the internal network, and that Hermes is not yet behind it (ADR-38, ADR-39) |
| Policy and audit | `policy.py`, `config/policy.json`, `audit.py`, `retention.py` | Level routing, tools per level, hot reload; the hash chain; what is purged and when |
| Evaluation | `scripts/evaluate*.py`, `scripts/stress.py`, `scripts/e2e_artifacts.py`, `scripts/adversarial.py`, `scripts/loadtest.py` | What "leaked" means (gold values, whole or in part, in the payload that left), the rule-of-three bound, the unmasked baseline, each attack and its pass condition, and the limits of synthetic templates |
