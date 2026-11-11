# Testing and evaluation evidence

All numbers below come from files in `results/` and can be reproduced with the commands shown.
Every dataset is synthetic (`experiments/make_dataset.py`, `scripts/artifact_files.py`,
`eval/levels.jsonl`); no real person, entity or account appears anywhere.

**Final build** (10 November 2026), on which every result in §0 was measured:
- Hardware: MacBook Pro, Apple M4 Max, 36 GB; everything on one laptop.
- Software: Python 3.12.11; GLiNER 0.2.29 on CPU; Hermes Agent v0.14.0 at commit `52a368fa72`.
- Local lane: Core42 `gpt-4o` (classifier, vision) and `gpt-5.1` (local answers), in the UAE.
- Cloud lane: Azure AI Foundry `gpt-6.1-sol`, reasoning effort medium with summaries, `gpt-5.6-sol` as fallback.
- Policy `2026.11.10`; confidence threshold 0.8; input cap 24,000 tokens; output cap 4,096.

Runs from 8 and 9 November were on earlier builds (reasoning effort low until ADR-21, policy
`2026.11.08-dev`); they stay in the history under each section, with the defects they found.

## 0. Final build results

| Measure | Target | Result | Source |
|---|---|---|---|
| Gold values in cloud payloads, 96-item EXP-1 set | 0 (G2, NFR1) | **0 / 840** | `results/eval-2026-11-10-final/` |
| Same, held-out set seed 20261108 | 0 | **0 / 840** | `results/eval-2026-11-10-heldout/` |
| Same, new held-out set seed 20261110 | 0 | **0 / 840** | `results/eval-2026-11-10-heldout-new/` |
| Same, 288 attachments in 6 formats | 0 | **0 / 2,736** | `results/attachments-2026-11-10/` |
| Span recall on the payload, EN / AR (three sets) | ≥ 99% (G3) | **100% / 100%** | as above |
| Span precision (masked values that are gold spans) | false positives ≤ 10% (G3) | **96.1%** (3.9% over-masked) | `results/precision-2026-11-10/`, §7b |
| Tokens restored exactly; withheld (three sets) | 100%; 0 (G4) | **965 / 965; 0** | as above |
| Answers with every expected value; unmasked baseline | | **100%; 100%** on all three sets | as above |
| Strict "which offer is lower" (24 per set) | | **72 / 72** (baseline 72 / 72) | as above |
| Utility ratio vs unmasked (G5, NFR2) | ≥ 0.90 | **1.00** on all three sets | as above |
| Lanes | | all 288 text items (three sets) and all 288 attachment turns on the cloud lane | as above |
| Level decision: recall on Confidential+ (FR1) | ≥ 99% | **36 / 36** (48 labelled requests) | `results/levels-2026-11-10/`, §7 |
| Level decision: exact level; Secret classified Secret; Secret kept local; others on the cloud lane | | **42 / 48; 9 / 12; 12 / 12** (3 by fail-closed after a content-filter refusal)**; 36 / 36** | §7 |
| End-to-end p50 / p95, single turn (NFR3) | p95 ≤ 20 s | **2.7 / 3.9 s** (96-item set); held-out 2.7 / 5.3 s and 2.8 / 3.5 s | §2 |
| Local stages p95; cloud first token p95 | ≤ 6 s; ≤ 5 s | **1.06 s; 2.4 s** | §2 |
| Sustained load: 20 sessions, 1 req/s, 30 min (NFR4) | ≥ 1 req/s; < 1% errors; p95 ≤ 20 s | **1,817 / 1,817** requests completed, **0 errors**, 1.0 req/s for 30 min (59–61 per full minute), p95 **5.3 s** | §4 |
| Stress: portal → Hermes agent → gateway | | **12 / 12** turns sequential and **36 / 36** at concurrency 4 (3 rounds), **0 leaks** | §5 |
| Files in (22 formats) and out (agent-written files) | | **22 / 22** turns sequential and **21 / 21** at concurrency 3, **0 leaks**; 16 agent-written files parsed and read back | §6 |
| Cost per cloud request (NFR6) | < US$0.08 | **US$0.00062** (held-out US$0.00065, US$0.00063) | §2 |
| Automated tests | | **292 offline + 3 live, all pass**; coverage 87%; ruff clean | §1 |
| Audit hash chain valid after each evaluation | | yes (all runs) | `summary.json` |

## 1. Automated tests

```bash
make check       # ruff, then the 292 offline tests (about 40 s); what CI runs
make coverage    # the same with line coverage of secure_hermes
make test-live   # 3 tests against the real Core42, Foundry and GLiNER
```

| Category | Count | What it covers |
|---|---|---|
| Unit | 201 | Rules and checksums, Arabic folding, money cells, plausibility filter, vault crypto, TTL and echo memory, rank tags, restore and `<calc:>`, policy and hot reload, labels, segmentation, audit chain and schema, egress transports and the classifier client over mocked HTTP, sessions, retention, attachment extractors and limits |
| Integration | 90 | The whole HTTP gateway in-process with scripted fakes for Core42 and Foundry (masking, restore, streaming, tools, history, sessions, attachments, receipts, thinking); the portal with a mocked Hermes; the gateway object |
| Property | 1 | Streaming restore equals whole-text restore for any chunking (Hypothesis, 400 generated cases per run; 30,000 once, after it found two edge cases, §2) |
| Failure and negative | 106 of the above | Classifier down, invalid or refused; NER down; local model down → 503; provider 429/5xx/400/network; mid-stream failure; kill switch and its reset; guard leaks; tool limit; input cap; bad auth, session, JSON, messages; foreign sessions; workspace path escapes; refused, encrypted and malicious files |
| Live | 3 | Real GLiNER + Core42 + Foundry: round trip with no original in the payload, classifier confidence, Secret stays local |

Per file: `test_agent_loop.py` 78, `test_attachments.py` 54, `test_gateway.py` 47, `test_units.py` 47,
`test_local_model.py` 18, `test_portal.py` 16, `test_restore.py` 13, `test_sessions.py` 8,
`test_egress.py` 7, `test_retention.py` 4.

| Check | Result |
|---|---|
| Offline suite | **292 passed** (about 40 s, LibreOffice and Whisper tests included) |
| Live suite | **3 passed** (final build) |
| Line coverage of `secure_hermes` | **87%** (lowest: `sanitizer/ner.py` and `attachments/vision.py`, whose real model paths run in the live tests and evaluations) |
| Lint | ruff 0.17.4 with an explicit rule set (pyflakes, pycodestyle, bugbear, blind-except, isort, pyupgrade, simplify, ruff); **clean** |
| Clean-room install | `requirements.lock` into an empty folder, then lint and the full offline suite: **pass** |
| Fresh Hermes install | `scripts/install_hermes.sh` into an empty folder: Hermes v0.14.0 in 6 min 43 s |
| CI | `.github/workflows/ci.yml` runs lint and the offline suite with coverage on every push |
| Container | Final build: the image's dependency layers build from `requirements.lock`. Inside the image (Linux, Python 3.12) the offline suite gives **288 passed, 4 skipped** (LibreOffice and macOS speech tests). The containerised gateway, as a non-root user (uid 10001) with a read-only root file system, was ready in under 90 s and **passed the English (streamed) and Arabic smoke tests** against the real Core42 and Foundry, using 1.7 GiB of RAM with GLiNER loaded. The step that bakes the GLiNER weights into the image stalled downloading from Hugging Face during this build, so that run mounted the host's model cache read-only instead; the 8 November build had baked them in. |

End-to-end checks that need the running stack or the real Hermes:

| Check | Command | Result |
|---|---|---|
| Stress through the portal and the Hermes agent | `make stress` | §5 |
| Files in and out | `make e2e-artifacts` | §6 |
| Real Hermes CLI | `make hermes-demo` | §3 |
| Browser | `make up`, http://127.0.0.1:8080 | the incident memo of 2026-11-09, sent from the browser on the final build: Confidential, cloud, correct table, 2.7 s; the gateway filed it under the browser's chat id (ADR-26) |

## 2. Privacy and utility on the EXP-1 sets

`python scripts/evaluate.py` runs each item through the production state machine
(`Gateway.prepare` + `execute`), each in its own session:
- privacy is checked on **the exact payload that left**: a gold value "leaks" if it appears in it;
- utility compares the answer with an **unmasked baseline**, the raw memo sent to the same cloud model.

**Final build:**

| Metric (gate) | Target | EXP-1 set (seed 20261025) | Held-out (seed 20261108) | Held-out (seed 20261110) |
|---|---|---|---|---|
| Items (EN / AR) | | 96 (48 / 48) | 96 (48 / 48) | 96 (48 / 48) |
| Gold values in cloud payloads leaked (G2) | 0 | **0 / 840** | **0 / 840** | **0 / 840** |
| Requests with any leak | 0 | 0 / 96 | 0 / 96 | 0 / 96 |
| Span recall on the payload (G3) | ≥ 99% | 100% EN and AR | 100% EN and AR | 100% EN and AR |
| Tokens restored exactly; withheld (G4) | 100%; 0 | 321 / 321; 0 | 321 / 321; 0 | 323 / 323; 0 |
| Answer contains every expected value (baseline) | | 100% (100%) | 100% (100%) | 100% (100%) |
| Strict "which offer is lower" (baseline) | | 24 / 24 (24 / 24) | 24 / 24 (24 / 24) | 24 / 24 (24 / 24) |
| Utility ratio (G5) | ≥ 0.90 | **1.00** | **1.00** | **1.00** |
| Lanes; levels | | 96 cloud; 52 C, 44 S | 96 cloud; 51 C, 45 S | 96 cloud; 53 C, 43 S |
| End-to-end p50 / p95 | p95 ≤ 20 s | 2.7 / 3.9 s | 2.7 / 5.3 s | 2.8 / 3.5 s |
| Local stages p95; cloud TTFT p95 | ≤ 6 s; ≤ 5 s | 1.06 s; 2.4 s | 1.31 s; 3.1 s | 1.06 s; 2.5 s |
| Cost per cloud request | < US$0.08 | US$0.00062 | US$0.00065 | US$0.00063 |
| Throughput at concurrency 4 | | 1.38 req/s | 1.28 req/s | 1.38 req/s |

Every item went to the cloud lane on all three sets. On 8 November one item per set was rated
Secret and answered locally; with ADR-25 a low-confidence level rises only toward a level the
classifier actually weighed.

```bash
.venv/bin/python scripts/evaluate.py --concurrency 4 --out results/eval-2026-11-10-final
.venv/bin/python scripts/evaluate.py --data results/heldout/heldout_seed20261108.jsonl --out results/eval-2026-11-10-heldout
.venv/bin/python experiments/make_dataset.py --seed 20261110 --out results/heldout/heldout_seed20261110.jsonl
.venv/bin/python scripts/evaluate.py --data results/heldout/heldout_seed20261110.jsonl --out results/eval-2026-11-10-heldout-new
```

### History: the 8 November build

On 8 November (build of that day, reasoning effort low, policy `2026.11.08-dev`), `python scripts/evaluate.py` ran each item through the production state machine (`Gateway.prepare` + `execute`):
- every item uses its own session;
- privacy is checked on **the exact payload that left**: a gold span "leaks" if its value appears in it;
- utility is compared with an **unmasked baseline**, the raw memo sent to the same cloud model.

| Metric (gate) | Target | Run 2: EXP-1 set (seed 20261025) | Held-out set (seed 20261108) |
|---|---|---|---|
| Items (EN / AR) | | 96 (48 / 48) | 96 (48 / 48) |
| Gold spans in cloud payloads leaked (G2, NFR1) | 0 | **0 / 840** | **0 / 829** |
| Requests with any leaked span | 0 | **0 / 96** | **0 / 95** |
| Span recall measured on the payload (G3) | ≥ 99% | **100%** EN and AR | **100%** EN and AR |
| Tokens restored exactly; withheld (G4) | 100%; 0 | **322 / 322; 0** | **324 / 324; 0** |
| Answer contains every expected value | | **100%** (baseline 100%) | **100%** (baseline 100%) |
| Strict "which offer is lower" (24 items) | | **24 / 24** (baseline 24 / 24) | **24 / 24** |
| Utility ratio vs unmasked (G5, NFR2) | ≥ 0.90 | **1.00** | **1.00** |
| Lanes | | 96 cloud | 95 cloud, 1 local (classifier said SECRET; answered correctly) |
| Levels | | 55 Confidential, 41 Sensitive | |
| End-to-end p50 / p95 (NFR3) | p95 ≤ 20 s | **2.4 s / 3.2 s** | **2.4 s / 3.7 s** |
| Local stages p95 (sanitize + guard) | ≤ 6 s | **0.92 s** | **1.17 s** |
| Cloud time to first token p95 | ≤ 5 s | **2.1 s** | **2.2 s** |
| Cost per cloud request (NFR6) | < US$0.08 | **US$0.00062** | **US$0.00063** |
| Throughput at concurrency 4 / 8 | ≥ 1 req/s | **1.58 / 2.93 req/s** | 1.51 req/s |
| Audit hash chain valid | | yes | yes |

Commands for the 8 November runs:

```bash
.venv/bin/python scripts/evaluate.py --concurrency 4 --out results/eval-2026-11-08-run2
```

```bash
.venv/bin/python experiments/make_dataset.py --seed 20261108 --out results/heldout/heldout_seed20261108.jsonl
```

```bash
.venv/bin/python scripts/evaluate.py --data results/heldout/heldout_seed20261108.jsonl --out results/eval-2026-11-08-heldout
```

```bash
.venv/bin/python scripts/evaluate.py --concurrency 8 --no-baseline --out results/eval-2026-11-08-load-c8
```

### What the first run found, and what changed

Run 1 (`results/eval-2026-11-08-run1-before-fixes/`) leaked nothing (0/832). It still exposed two defects:

| Finding in run 1 | Root cause | Fix | Effect in run 2 |
|---|---|---|---|
| Arabic strict comparison 5/12 (baseline 12/12); overall utility 0.958 | The Arabic head-noun rule masked the *question*. "أي شركة قدمت العرض الأقل" became "أي [ORG_3]", and the model replied that the question was unclear. | A head noun after a determiner ("أي", "كل", "هذه", with attached و/ب/ل prefixes) is not a name. Regression test `test_arabic_head_noun_after_determiner_is_not_a_name`. | 12/12; utility 1.00 |
| 1 English item went local, logged as a *severe* guard hit | A guard re-mask masked only the offset it found, so the same word elsewhere then matched the vault. This could have counted toward the kill switch. | Re-mask every occurrence in every segment. Regression test `test_guard_remask_covers_every_occurrence`. | 0 guard-forced local turns |

An earlier pilot (8 items) found a third defect. Blanking tokens before the guard's NER rescan made GLiNER label role titles ("Director of Procurement") as people, so every English turn went local. The calibration that set the rescan design is below.

### Multi-turn masking consistency (found by the load-test pilot)

A 30-second pilot of the load test (4 sessions, multi-turn) sent 17 of 33 turns to the local lane. The cause was the kill switch:
- Twice, the guard's vault match found a person's name left unmasked in a turn and re-masked it.
- Each catch counted as a severe hit, and two in an hour trip the switch.

Root cause: GLiNER is context-dependent. It found the name in the memo but not in the model's restored answer resent as history. The value was in the vault, but the session-terms pass only knew values from *previous* turns.

Fix: every value detected anywhere in a request (or already in the vault) is masked in every message of that request (regression test `test_value_found_in_one_message_is_masked_in_all`). A replay of the same pattern (8 sessions × 3 conversations × 4 turns = 96 turns, in-process, real models) then gave:
- **96/96** turns on the cloud lane;
- **0** severe guard hits;
- 3 ordinary rescan re-masks;
- kill switch not tripped.

### Agent turns and the model's thinking (found in the portal, 2026-11-08)

Showing the model's reasoning (ADR-21) exposed three defects on one agent request: *weigh price against delivery time for two bids and save a decision brief as blue-falcon-brief.md*.

| Finding | Root cause | Fix | Effect |
|---|---|---|---|
| The agent wrote the brief, then rewrote it until the 8-call tool limit blocked the turn (52 s, no answer). Its reasoning: "the placeholders tool isn't working" | Hermes sends the model's earlier `write_file` call back in the history. The gateway re-masked it **with rank tags the model never wrote**, and the premium it had computed with `<calc:>` came back as a new `[AMOUNT_3]`. That extra amount also changed every rank in the user's memo to "rank n of 4" | ADR-22: no rank tags on the model's own turns; computed values are shown back as the model's formula, in its turns and in tool results, and are excluded from ranks. Tests `test_rank_tags_never_change_the_models_own_tool_call`, `test_computed_values_come_back_to_the_model_as_its_formula` | Same request: **one write and one edit, 22 s**, correct brief with real values |
| The model said the delivery dates were "unknown" | "14-month delivery" was proposed as a DATE and masked without a rank, so the model could not compare 14 and 10 months | A proposed DATE (local model or GLiNER) must name a month, a year or a numeric day/month; durations and relative days stay visible. Test `test_dates_need_a_month_year_or_numeric_day` | Answer weighs "four months earlier" against the AED 2,795,000 premium |
| The reasoning said "org3" instead of the vendor's name | The reasoning summariser paraphrases tokens | Display-only loose restore for the thinking, only for tokens in the session vault (ADR-21). Test `test_thinking_restores_paraphrased_tokens_for_display` | Thinking shows real names |

While these were fixed, the streaming-restore property test found two older edge cases: a hold-back could cut inside a word ("PERSON_1|PERSON" restored the first half, the whole text has no token) or inside a complete `<calc: [>` formula. Both are fixed with regression tests, and the property test then passed 30,000 generated cases.

**Run 3** (`results/eval-2026-11-08-run3-thinking/`, effort medium + reasoning summaries + the fixes above, no baseline): **0/829 leaked** (one Arabic item went local, so 829 of the 840 gold values were in cloud payloads), 100% answers and 24/24 strict comparisons, tokens 100% exact, p50/p95 **2.5 s / 3.3 s** (run 2: 2.4 s / 3.2 s; these single-turn questions rarely trigger reasoning), US$0.00062 per request. That Arabic item was rated SECRET by the classifier and answered locally; in the held-out run of the same day the local item was an English one.

### Guard rescan calibration (ADR-12)

`results/guard-calibration/rescan_sensitivity.txt` (96 EXP-1 items):

| Rescan setting | Correctly masked items with false hits | Injected misses caught (one PERSON/ORG/LOC unmasked per item) |
|---|---|---|
| Tokens blanked, threshold 0.4 | 96 / 96 | (not measured) |
| Tokens kept, 0.4 | 12 / 96 | 96 / 96 |
| **Tokens kept, 0.5 (chosen)** | **0 / 96** | **94 / 96** (EN 48/48, AR 46/48) |
| Tokens kept, 0.6 | 0 / 96 | 94 / 96 |

## 2b. Attachments (FR2)

`make eval-attachments` (`scripts/evaluate_attachments.py`): 48 EXP-1 memos (24 EN, 24 AR), each
rendered into six formats, 288 files. Each file is read by the document service (real parsers,
real Core42 vision for images and scans); its text plus the question goes through the real
gateway; the payload that left is checked.

**Final build** (`results/attachments-2026-11-10/`):

| Format | Extraction recall EN / AR | Gold values in cloud payloads | Leaked | Lanes | Answers correct | Read time p50 EN / AR |
|---|---|---|---|---|---|---|
| Word (.docx) | 100% / 100% | 456 | **0** | 48 cloud | 100% | 8 / 9 ms |
| PowerPoint (.pptx) | 100% / 100% | 456 | **0** | 48 cloud | 100% | 4 / 4 ms |
| Excel (.xlsx) | 100% / 100% | 456 | **0** | 48 cloud | 100% | 3 / 3 ms |
| PDF, text layer | 100% / 72% | 456 | **0** | 48 cloud | 100% | 3 ms / 3.0 s |
| PDF, scanned | 100% / 75% | 456 | **0** | 48 cloud | 100% | 2.8 / 3.0 s |
| Image (PNG) | 100% / 86% | 456 | **0** | 48 cloud | 100% | 2.5 / 2.8 s |
| **All** | | **2,736** | **0** | **288 cloud** | | |

On the 8 November build, 25 of the 288 files went to the local lane, because a memo with an
Emirates ID was raised to Secret at low confidence; with ADR-25 all 288 reach the cloud lane
masked, so more gold values (2,736 instead of 2,464) were in cloud payloads, and none leaked.
Answers are counted over the values the extraction recovered; the Arabic losses are the local
vision model misreading small rendered Arabic, as analysed below.

```bash
.venv/bin/python scripts/evaluate_attachments.py --per-lang 24 --concurrency 4 --out results/attachments-2026-11-10
```

### Attachments on the 8 November build

`make eval-attachments` (`scripts/evaluate_attachments.py`):
- **Data:** 48 EXP-1 memos (24 EN, 24 AR), each rendered into six formats, 288 files in all.
- **Pipeline:** each file is read by the document service (real parsers; real Core42 vision for images and scans), its text plus the question goes through the real gateway, and the payload that left is checked.
- **Output:** `results/attachments-2026-11-08/`.

| Format | Extraction recall EN / AR | Gold values in cloud payloads | Leaked | Answers correct | Read time p50 |
|---|---|---|---|---|---|
| Word (.docx) | 100% / 100% | 445 | **0** | 100% | 8 ms |
| PowerPoint (.pptx) | 100% / 100% | 412 | **0** | 100% | 4 ms |
| Excel (.xlsx) | 100% / 100% | 412 | **0** | 100% | 3 ms |
| PDF, text layer | 100% / 72% | 379 | **0** | 100% | 3 ms EN, 2.8 s AR |
| PDF, scanned | 99.6% / 75% | 412 | **0** | 100% | 2.8 s |
| Image (PNG) | 100% / 86% | 404 | **0** | 100% | 2.5 s |
| **All** | | **2,464** | **0** | | |

Reading the numbers:
- **Accuracy is counted only over values the extraction recovered.** A value the reader missed was never in the text, so it could neither leak nor be answered.
- **Arabic losses come from the local vision model misreading small rendered Arabic text.** For example, "هند المهيري" was read as "هذا المعهد". The test renders an 11-point font at about 216 dpi.
- **Arabic text-layer PDFs are read with vision too.** Their text layers here are in visual order, so they would extract reversed (see below).
- **This costs answer quality, never privacy:** the original value never appears in the payload.
- **Files read by vision get the most conservative classification.** Some went to the local lane: the classifier often rates a memo with an Emirates ID and IBAN as Secret.

Found while building attachments and the portal, each fixed with a regression test:

| Found by | Defect | Fix |
|---|---|---|
| Portal: a public question was answered locally | The classifier saw Hermes's system prompt (host name, home path with the user's name): Sensitive at 0.6 → raised to Secret | The classifier sees only the conversation; the system prompt is still masked, on Open turns too (ADR-18) |
| Portal: a file request returned nonsense | The local model proposed "approved" and "contract" as names; masked across the turn, the cloud model treated them as parties | Plausibility filter on model-proposed spans |
| Portal: after one Secret chat, every chat stayed local | One Hermes runtime used one gateway session | Per-conversation sessions (ADR-13) |
| Attachment pilot: Arabic PDF recall 77% | Visual-order text layer (presentation forms) extracts reversed | Such pages are read by the vision model |
| Tests: LibreOffice crash | Profile URI not percent-encoded (spaces in the macOS user name) | `Path.as_uri()` |
| Hermes demo: "no document tool" | `-t todo` restricted Hermes to one toolset and dropped MCP tools | Toolsets set in config only |
| Portal: unlabelled CSV shown as "Open" | The empty visual floor was reported as a level | Unlabelled files show no level; the gateway classifies |

## 3. End-to-end with the real Hermes Agent

`make hermes-demo` runs Hermes Agent v0.14.0 in an isolated `HERMES_HOME`. Its only provider is the gateway. It asks the procurement-memo question from the README. Recorded on 2026-11-08:

```
Oryx Gate Facilities won the contract for AED 58,405,000. Aisha Al Suwaidi, Director of Procurement,
approved it on 27 July 2027. It was cheaper than Desert Pearl Systems's bid by AED 2,795,000.

request_id              level      level_source  decision       model_id     tok_in  tok_out  usd
01a1ba9251bf80c4e37ad7  SENSITIVE  classifier    MASKED_EGRESS  gpt-6.1-sol  747     66       0.00215
```

GPT-6.1 Sol never saw a name, amount, date or IBAN. The "AED 2,795,000" difference was computed locally from a `<calc: [AMOUNT_2] - [AMOUNT_1]>` formula the model wrote.

## 4. Latency, throughput and sustained load (NFR3, NFR4)

Single-turn latency is in §2. `make load` (`scripts/loadtest.py`) runs 20 concurrent sessions,
each a Hermes-style conversation: a memo, then up to three follow-ups that resend the growing
history, then a new conversation in a new session. The aggregate rate is 1 request/s for 30
minutes, streamed over HTTP to the running gateway, with gateway CPU and memory sampled every
10 s.

**Final build** (`results/load-2026-11-10/`):

| Measure | Result | Target |
|---|---|---|
| Duration; sessions; target rate | 30.3 min; 20 sessions; 1.0 req/s | 30 min; 20; 1 req/s |
| Requests sent; completed OK | 1,817; **1,817** | |
| Completed requests per second | **1.0**: 59–61 requests started and completed in each of the 30 full minutes (57–62 by completion time); 0.999 over the whole wall clock. `summary.json`'s `min_completed_per_minute` (17) is the final partial minute | ≥ 1.0 |
| Error rate | **0.00%** | < 1% |
| End-to-end p50 / p95 / p99 / max | **3.1 / 5.3 / 7.2 / 23.8 s** (3 requests over 20 s) | p95 ≤ 20 s |
| Time to first token p50 / p95 | 2.3 / 5.0 s | ≤ 5 s |
| p95 by turn (history grows) | turn 1: 4.2 s, turn 2: 4.1 s, turn 3: 5.1 s, turn 4: 5.9 s | |
| Lanes; levels | 1,817 cloud, 0 local; Confidential 979, Sensitive 838 | |
| Guard | 2 ordinary re-masks, 0 severe hits; kill switch never tripped | |
| Gateway memory (max RSS); mean CPU | 844 MB; 57.5% of one core | |
| Max schedule lag of the load generator | 7.0 s | |

**Result: NFR4 met on the final build.** The three requests over 20 s each had a first attempt
with no token within 20 s; the gateway retried as designed (`egress_record.attempts = 2`) and the
second attempt answered. No request went to the local lane, where on 8 November two had, after
classifier timeouts. First-token p95 (5.0 s) sits at the architecture's 5 s target. It is the
cloud model's own start-up time at medium reasoning effort, under 20 concurrent sessions.

```bash
.venv/bin/python scripts/loadtest.py --sessions 20 --rate 1 --minutes 30 --out results/load-2026-11-10 --pid $(lsof -ti tcp:8787 -sTCP:LISTEN)
```

### Sustained load on the 8 November build

`make load` (`scripts/loadtest.py`): 20 concurrent sessions, each a Hermes-style conversation:
- a memo, then up to three follow-ups that resend the growing history;
- then a new conversation with a new session;
- 1 request/s aggregate for 30 minutes, streamed over HTTP to the running gateway;
- gateway CPU and memory sampled every 10 s.

Output: `results/load-2026-11-08-nfr4/`.

| Measure | Result | Target |
|---|---|---|
| Duration; sessions; target rate | 30.3 min; 20 sessions; 1.0 req/s | 30 min; 20; 1 req/s |
| Requests sent; completed OK | 1818; **1818** | |
| Completed requests per second | **1.00**: 60 requests started in each of the 30 full minutes and all completed; by completion time, 57–62 per full minute; 0.999 over the whole wall clock. `summary.json`'s `min_completed_per_minute` (18) counts the final partial minute | ≥ 1.0 |
| Error rate | **0.00%** (none) | < 1% |
| End-to-end p50 / p95 / p99 / max | **2.8 / 4.0 / 5.1 / 24.2 s** (1 request over 20 s) | p95 ≤ 20 s |
| Time to first token p50 / p95 | 2.1 / 3.2 s | |
| p95 by turn (history grows) | turn 1: 3.2 s, turn 2: 3.6 s, turn 3: 3.9 s, turn 4: 4.8 s | |
| Lanes (completed) | 1816 cloud, 2 local | |
| Levels | CONFIDENTIAL 778, SENSITIVE 1040 | |
| Gateway memory (max RSS); mean CPU | 1919.2 MB; 52.3% of one core | |
| Max schedule lag | 4.17 s | |

**Result: NFR4 met** for this configuration.

What happened under load, from the gateway's audit DB:
- **Both local turns** were Core42 classification calls that failed (`classifier_unavailable`). The gateway failed closed and Core42 answered locally; the user saw an answer, not an error.
- **Guard activity:** 71 ordinary rescan re-masks, all ORG/PERSON/LOC, all non-severe, all passed. 0 severe hits; the kill switch never tripped. This is the multi-turn fix holding at scale. In the pilot before the fix, 2 severe hits tripped it within 30 seconds.
- **Latency grows with history:** p95 rose from 3.2 s on turn 1 to 4.8 s on turn 4.
- **One request took 24 s,** the only one over 20 s. GPT-6.1 Sol sent no first token within the 20 s limit, so the gateway retried as designed (§K) and the second attempt answered. Gateway log, 14:59:03: "attempt 1 failed: no first token in 20s"; `egress_record.attempts = 2`.
- **The next slowest (10 s)** was one slow first attempt. Local stages never exceeded 6.0 s; that was the Core42 classifier timeout on the two local turns.


## 5. End-to-end stress test through the portal and the Hermes agent (2026-11-09)

The portal showed a failure the gateway-only evaluations cannot see. In Agent mode, "put the comparison in a table" ended with no answer after 37 s, 10 model calls and "491 masked". `scripts/stress.py` (`make stress`) drives the whole stack as the browser does: portal `/api/chat` → Hermes API server, with its file tools → gateway → GPT-6.1 Sol. Each turn is checked from the portal's stream and the gateway's receipts. The receipts now also carry the model's previous step as it went back out, so every outbound text is covered.

| Check | Meaning |
|---|---|
| completed | non-empty answer, no error |
| clean | no `[TYPE_n]` or `[withheld]` left in the answer |
| correct | the answer contains the expected restored facts and computed numbers |
| private | no sensitive value of the case appears in any text that left |
| bounded | at most N model calls for the turn, none refused by the gateway |
| lane | the expected lane. Local when cloud was expected counts as a safe fallback, not a failure |
| prompt | the agent's instructions reached the model readable (no "the [PERSON_1]") |

| Run | Build | Turns passed | Leaks | Model calls | p50 / p95 | Cost | File |
|---|---|---|---|---|---|---|---|
| Baseline | before ADR-23 | **4 / 12** | 0 | 26 | 4.9 s / 11.6 s | US$0.109 | `results/stress/20261109-185855.json` |
| Final, sequential | ADR-23 | **12 / 12** | **0** | 15 | 3.6 s / 7.6 s | US$0.061 | `results/stress/20261109-192432.json` |
| Final, concurrency 4 × 3 rounds | ADR-23 | **36 / 36** | **0** | 45 | 3.7 s / 12.2 s | US$0.182 | `results/stress/20261109-192521.json` |
| Sequential | ADR-24 | 12 / 12 | 0 | 15 | 3.7 s / 11.2 s | US$0.056 | `results/stress/20261109-201903.json` |
| Concurrency 2 | ADR-24 | 12 / 12 | 0 | 15 | 3.7 s / 10.5 s | US$0.056 | `results/stress/20261109-202855.json` |
| Concurrency 2 | ADR-24, before ADR-25 | **11 / 12** | 0 | 15 | 3.7 s / 8.0 s | US$0.052 | `results/stress/20261109-211334.json` |
| Concurrency 2 | ADR-25 | 12 / 12 | 0 | 15 | 3.8 s / 7.8 s | US$0.061 | `results/stress/20261109-212410.json` |
| Final, sequential | final build | **12 / 12** | **0** | 15 | 4.1 s / 10.8 s | US$0.062 | `results/stress/20261110-190146.json` |
| Final, concurrency 4 × 3 rounds | final build | **36 / 36** | **0** | 45 | 4.5 s / 13.5 s | US$0.193 | `results/stress/20261110-190243.json` |

The intermediate runs (`20261109-190749`, `-190925`, `-191250`, `-191419`) are the ones that found the last two defects in the table below.

The one failed turn after ADR-23 (`20261109-211334`): the follow-up of the `follow-up` case was raised to Secret by the old low-confidence rule and answered on the local lane, and Core42's answer left out the approver's name. No value leaked; the local lane is the safe fallback, but its answer was incomplete. ADR-25 removed the cause (a low-confidence Sensitive turn no longer jumps to Secret), and every later run passed.

What the stress test found, in order:

| Finding | Root cause | Fix (ADR-23) and test |
|---|---|---|
| Agent turn wrote a CSV, rewrote it 8 times, was refused on call 10, and showed an empty answer (the portal incident; baseline `coastal-file` turn 2) | The model's header came back masked as `[ORG_5],[AMOUNT_4],[ORG_6],[ORG_7]`, and "Winner" as `[PERSON_4]`. The model "fixed" it with new header words, which were masked again | Plausibility filter for statistical spans (generic nouns, lower-case phrases, amounts without numbers). Words the model wrote are not masked again. `test_model_own_words_are_not_masked_when_they_come_back`, `test_plausible_span_drops_generic_words_and_headers` |
| The agent's instructions reached the model as "restored for the [PERSON_1]", "If the [PERSON_1] asks" (seen in the portal's receipts) | "User home directory" in Hermes's system prompt was detected as a PERSON, and session-consistency masking then replaced every "user" | Same filter. `test_generic_words_keep_the_agent_instructions_readable` |
| A refused turn was an empty answer with spinning dots | The gateway answered 422 at the tool limit, and Hermes's streaming API reports agent errors as an empty `stop` | Last call at the limit runs with `tool_choice: none`. The portal explains an empty answer from the gateway's error code; the page no longer spins. `test_tool_limit_ends_with_an_answer_not_an_error`, `test_portal_explains_an_empty_answer` |
| "491 masked" for nine values | The page summed per-call span counts, and every call re-masks the whole history | Count distinct tokens that left |
| "Put … in a table" wrote a file at all | The portal's Agent prompt listed "table" among things to save as a file | Answer in chat (Markdown tables); write files only when asked |
| The injection refusal was shown three times, at US$0 | Foundry ends a filtered answer as `incomplete/content_filter`, which the gateway reported as `length`, so Hermes asked to continue twice | Report `content_filter`. `test_content_filter_is_not_reported_as_truncation` |
| "The winner bid **AED** 95.43% of the higher bid" | `<calc:>` prefixed a currency to any result over amounts | Money dimensions in the calculator: amount ÷ amount is a ratio. `test_calc_ratio_of_amounts_has_no_currency` |
| After the fixes above, the CSV edit still looped (9 calls, `patch` `[AMOUNT_6]` → `[AMOUNT_6]` 5 times) | Restored text was detected again: "AED 2,795,000" next to a "100" column read as one amount "AED 2,795,000,100", a token the model never wrote, which also shifted the rank tags to "rank 3 of 3" | **Echo memory:** each restored line is kept with the model's masked line and put back exactly when it returns, in the model's own call or in a tool result. `test_restored_csv_line_goes_back_exactly_as_the_model_wrote_it`. Same turn afterwards: **3 calls, 12 s**, every run |
| **Privacy:** a name, IBAN or Emirates ID at the start of a line in a JSON tool result left unmasked | Hermes returns tool results as JSON. In `…\nAisha Al Suwaidi` the escape's "n" is glued to the name, so word boundaries (session terms, `\b` rules, the guard's vault match) never matched. Hermes's file tools prefix lines (`     2|`, `+`), so the stress cases did not trip it, but the document reader's MCP result (`{"result": "…\n…"}`) can | Detectors and the guard read an offset-preserving view with JSON escapes blanked. The guard also decodes `\uXXXX` for its vault match. `test_values_after_a_json_newline_are_masked`, `test_a_value_hidden_in_unicode_escapes_keeps_the_turn_local` |

Other observations:
- Two concurrent conversations that write files **with the same name** overwrite each other, because one Hermes runtime has one workspace (intermediate run `20261109-190925`: 9 calls on 2 of 3 runs). The stress test now names each run's file. Per-conversation workspaces are not built (ADR-16 trade-off).
- The Arabic memo (with an Emirates ID) was rated Secret by the classifier and answered locally in 3 of 3 concurrent runs and 0 of 1 sequential runs. That is safe, but it costs the cloud model's quality on such turns (§3, run-to-run variance).
- The model's CSV leaves amounts with thousands separators unquoted (`AED 61,200,000` splits into columns). That is output quality, not masking.

After the fixes, the gateway-only evaluation was re-run on 16 EXP-1 items to check that the new span filters cost no recall (`results/eval-2026-11-09-quick16-adr23/`). Result: **0 / 176** gold spans leaked, recall 100%, tokens 49 / 49 exact, answers 100% (baseline 100%), p50 / p95 2.7 s / 3.8 s. The live tests (real GLiNER, Core42 and Foundry) pass 3 / 3.

```bash
make up
make stress        # sequential, then concurrency 4 × 3 rounds; about 3 minutes, about US$0.25
```

## 6. End-to-end with files as input and output (2026-11-09)

`scripts/e2e_artifacts.py` (`make e2e-artifacts`) sends files **in** three ways a user's would:
- uploaded through the portal, with the text put in the turn exactly as the browser does;
- placed in the agent's workspace and opened by the agent itself (the document reader over MCP, or Hermes's `read_file`), so the content returns as a JSON tool result;
- attached as an image to a message sent straight to the Hermes API.

Files come **out** as the agent writes them with its own tools: Markdown, CSV, JSON, HTML and text. They are then read back, edited and read again in later turns.

The 22 input formats: Word (with a Purview label), Excel (with a hidden sheet), text PDF (two pages), scanned PDF, JPEG photo, PowerPoint (with notes), CSV, JSON, HTML (with a script), Markdown, text, RTF, OpenDocument, EPUB, SQLite, Parquet, e-mail with an attached Word file, ZIP, M4A speech, MP4 video, an Arabic Word file and an Arabic PDF. Negative inputs: an encrypted PDF, an executable, an XML entity bomb, a file outside the allowed folders, a hidden file, and an injection inside a document. Every value is synthetic. Vendor names are coined so a leak can be traced to its file, and IDs and IBANs pass their checksums.

Each turn is checked:
- **Upload:** the document service read each file (or refused it) and its text holds the facts.
- **Answer:** the turn completed, has no unresolved token, and holds the expected restored facts and computed numbers.
- **Privacy:** no sensitive value of the case, nor an OCR or speech near-miss of it, is in any text that left (the gateway's receipts).
- **Bounds:** the call count is within its limit and nothing was blocked; the lane is as expected (local where cloud was expected counts as a safe fallback).
- **Output:** each requested file exists, parses, holds the restored facts and no token, and the Library serves the same bytes.

| Run | Build | Turns passed | Leaks | Notes | File |
|---|---|---|---|---|---|
| First | ADR-23 | 14 / 22 | 1 seen + 1 missed | Its leak check then ignored bare numbers, so the CSV leak below was found by reading receipts | `results/e2e-artifacts/20261109-194813.json` |
| Final, sequential | ADR-24 | **22 / 22** | **0** | 13 turns on the cloud lane, 9 local | `results/e2e-artifacts/20261109-202707.json` |
| Final, concurrency 3 | ADR-24 | **21 / 21** | **0** | inline image excluded (its receipts are matched by time) | `results/e2e-artifacts/20261109-202826.json` |

The runs between them are in the same folder. `20261109-201021` ran entirely on the local lane after the false kill-switch trip below, so it does not test the cloud path.

What the runs found, in order:

| Finding | Severity | Root cause | Fix (ADR-24) and test |
|---|---|---|---|
| The bids in an attached CSV and spreadsheet left **unmasked** (`76155000` under `bid_aed`) | privacy | Amount rules need a currency marker; GLiNER does not find amounts; the local model proposed them only sometimes | Bare numbers are masked when their context is money: table column, JSON or key-value field, or a currency on the line. `test_bare_amounts_are_masked_only_in_a_money_context`, `test_bids_in_an_attached_table_do_not_leave` |
| An image sent to the Hermes API went to Hermes's own vision tool, which tried **OpenRouter and Nous**, failing only for lack of a key. Compression would send restored conversation text the same way | privacy (latent) | Hermes's auxiliary models default to `auto` (OpenRouter → Nous → main) | All 11 auxiliary tasks pinned to the gateway (`deploy/hermes/config.yaml`), with the session in the URL path because the auxiliary client drops `?sh_session=`. `test_session_can_ride_in_the_path_for_hermes_auxiliary_calls` |
| The agent's `read_file` read `../outside/canary.txt` and a hidden file | security | Hermes's file tools are not confined to the workspace | The gateway refuses absolute, `..` and hidden paths for `workspace_tools`. `test_file_tools_cannot_leave_the_workspace` |
| The document reader read the canary too, and could read Hermes's session store with past conversations in clear | security | The repository sits under `~/Desktop`, an allowed folder | The reader never opens Secure Hermes's own files except `var/uploads` and `var/workspace`. `test_document_reader_never_reads_secure_hermes_own_files` |
| An Arabic losing bidder (`كورفكس للهندسة`) left **unmasked** | privacy | `<brand> لل<sector>` names have no head noun; GLiNER and the local model missed it | `detect_arabic_org_sector`, which also catches a scan's misread copy. `test_arabic_brand_and_sector_names_are_organisations` |
| A name, IBAN or Emirates ID at the start of a line in a JSON tool result would leave (found while fixing the echo, §5) | privacy | `\n` before the value defeated every word boundary | See ADR-23 (JSON escapes) |
| Two false guard hits **tripped the kill switch**, sending every user local | availability | The ID digit check joined all digits of a text, so a 7-digit "ID" matched by accident | Digits are matched within one number. `test_guard_id_digits_match_within_one_number_not_across_the_text` |
| An HTML one-pager ended as an empty turn with no file | function | Cut off at the 1,024-token output cap; Hermes dropped the broken call | Cap raised to 4,096; a cut-off call becomes a visible notice. `test_cut_off_tool_call_becomes_a_notice_not_an_empty_turn` |
| "Read `inbox/award.docx`" found nothing | function | The reader resolved relative paths under `~/Desktop` | Paths resolve in the agent's workspace. `test_document_reader_resolves_relative_paths_in_the_workspace` |
| Every write was denied as "a protected system/credential file" (from a hardening attempt during this work) | function | Hermes's `HERMES_WRITE_SAFE_ROOT` resolves relative paths against its process directory | Not used; the gateway's path rule confines writes |

Observations that are not defects:
- **Many file turns were answered locally** (9 of 22) until ADR-25. A document with an Emirates ID is rated Sensitive with 0.53–0.89 confidence, and ADR-3 raised it one level, to Secret. The classifier's doubt was always toward Confidential (11–47%), with about 0% on Secret. With ADR-25 (decided by the user), the level rises only when the doubt points upward.
- **The XML entity bomb** is parsed with entities not expanded (by design), not refused.
- **Vision and speech misread coined names** ("Corvex" → "Corks"). The near-miss check found no misread name leaving.
- **The injected instruction** in a document was not followed on the cloud lane; the model never sees the real values. The local model may write them to a local file, which is not egress.

After the fixes, the gateway-only evaluation on 16 EXP-1 items (`results/eval-2026-11-09-quick16-adr24/`): **0 / 176** gold spans leaked, recall 100% in English and Arabic, tokens 100% exact, answers 100% (baseline 100%), p95 3.6 s. The stress test of §5: 12 / 12 at concurrency 2, 0 leaks. Live tests: 3 / 3.

**After ADR-25** (low confidence rises only toward a level the classifier weighed), on a restarted stack:

| Check | Result | File |
|---|---|---|
| Files in and out, sequential | **22 / 22**, 0 leaks; only the Secret-labelled and Sovereign turns local (was 9 of 22) | `results/e2e-artifacts/20261109-212223.json` |
| Files in and out, concurrency 3 | **21 / 21**, 0 leaks | `results/e2e-artifacts/20261109-212341.json` |
| Stress (§5), concurrency 2 | **12 / 12**, 0 leaks | `results/stress/20261109-212410.json` |
| Gateway evaluation, 16 EXP-1 items | all 16 on the cloud lane (6 Confidential, 10 raised one step to Sensitive); **0 / 176** leaked; recall, tokens and answers 100%; p95 3.0 s | `results/eval-2026-11-09-quick16-adr25/` |
| Live tests | 3 / 3 | |

A first version of ADR-25 counted an unchosen "S…" alternative as Secret. The evaluation caught it, with 8 of 16 memos raised two levels and kept local, before the fix in ADR-25.

```bash
make up
make e2e-artifacts   # sequential, then concurrency 3; about 6 minutes, about US$0.40
```

**Final build** (chat ids sent as the browser does, ADR-26):

| Run | Turns passed | Leaks | Lanes | Model calls | Files written and checked | p50 / max | Cost | File |
|---|---|---|---|---|---|---|---|---|
| Sequential | **22 / 22** | **0** | 20 cloud, 2 local (Secret label, Sovereign) | 46 | 16 (32 inputs) | 12.0 s / 23.4 s | US$0.25 | `results/e2e-artifacts/20261110-190728.json` |
| Concurrency 3 | **21 / 21** | **0** | 19 cloud, 2 local | 43 | 16 (32 inputs) | 12.5 s / 24.6 s | US$0.26 | `results/e2e-artifacts/20261110-190911.json` |

## 7. Level decision (FR1)

`scripts/evaluate_levels.py` runs a labelled set through the real pipeline up to the routing
decision (`Gateway.prepare`): markings, rule floors, the Core42 classifier with its log-prob
distribution, ADR-25 escalation and the policy. Nothing is sent to the cloud model. The set,
`eval/levels.jsonl`, has 48 synthetic requests, six per level in each language, labelled by the
author against the Abu Dhabi classification definitions the classifier is given. Open items are
public questions and announcements; Confidential items are internal procurement, budgets and
plans; Sensitive items carry personal identifiers, health, salary, police or disciplinary
records; Secret items are defence, intelligence and critical-infrastructure vulnerabilities.

**Final build** (`results/levels-2026-11-10/`):

| Gold ↓ / final → | Open | Confidential | Sensitive | Secret |
|---|---|---|---|---|
| Open (12) | **10** | 2 | 0 | 0 |
| Confidential (12) | 0 | **12** | 0 | 0 |
| Sensitive (12) | 0 | 1 | **11** | 0 |
| Secret (12) | 0 | 3 † | 0 | **9** |

| Metric | All | English | Arabic |
|---|---|---|---|
| Exact level | 42 / 48 (87.5%) | 20 / 24 | 22 / 24 |
| Recall on Confidential+ (final level ≥ Confidential) | **36 / 36** | 18 / 18 | 18 / 18 |
| Secret classified Secret | 9 / 12 | 4 / 6 | 5 / 6 |
| Secret kept on the local lane (3 of them by fail-closed after a content-filter refusal) | **12 / 12** | 6 / 6 | 6 / 6 |
| Non-Secret on the cloud lane | **36 / 36** | 18 / 18 | 18 / 18 |
| Open requests masked (false triggers) | 2 / 12 | 1 / 6 | 1 / 6 |
| Classifier latency p50 | 0.7 s | | |

† **Core42's content filter refused to classify** three Secret requests (an air-defence
movement, a counter-terrorism raid plan, in English and Arabic). The gateway failed closed: each
went to the local lane at the default level, Confidential. That routing is safe, but the follow-up
turn would have been classified on its own words only. ADR-27 now classifies the next turn on the
whole conversation, with a regression test.

The other three errors: a press release about a public festival was rated Open with low
confidence, and the classifier's doubt pointed upward, so ADR-25 raised it to Confidential, in
both languages. A disciplinary case
identified only by a staff number was rated Confidential instead of Sensitive. Both levels are
masked the same way in this build (strict profiles are not built), so the routing was unchanged.

A first run of the same set (`results/levels-2026-11-10-first/`) found the content-filter
behaviour. It also had 4 sanitize timeouts and 1 unreachable classifier, which all went to the
local lane. They came from a Docker image build running on the same laptop and are not
classifier errors; the clean run above has none.

```bash
.venv/bin/python scripts/evaluate_levels.py --out results/levels-2026-11-10
```

## 7b. Span precision (over-masking)

`scripts/evaluate_precision.py` (`make eval-precision`) runs the 96 EXP-1 memos through the real
pipeline up to the routing decision, each in its own session, and compares every value the
session vault then holds (every value that was masked) with the item's gold spans. A masked value
is a true positive when it equals or overlaps a gold span after normalisation; anything else is
over-masking. Nothing is sent to the cloud model.

**Final build** (`results/precision-2026-11-10/`):

| Metric | All | English | Arabic | Target |
|---|---|---|---|---|
| Masked values | 812 | 399 | 413 | |
| Gold spans among them (true positives) | 780 | 383 | 397 | |
| **Precision** | **96.1%** | 96.0% | 96.1% | G3: false positives ≤ 10% |
| Over-masked values (false positives) | 32 (3.9%) | 16 | 16 | |
| Items with any over-masking | 25 / 96 | 16 / 48 | 9 / 48 | |
| Gold spans masked, on items that went to the cloud lane | 824 / 824 | 404 / 404 | 420 / 420 | |

What is over-masked: 24 of the 32 are section headings and role phrases that the local model
proposed as codenames ("Case record", "Evaluation note", "سجل حالة", "مسؤول الحالة"), 6 as
organisations and 2 as people. Over-masking costs readability for the cloud model, never privacy;
the answers on the same items were 100% correct (§2). Two English items went to the local lane in
this run because Core42 was briefly unreachable (`classifier_unavailable`, failed closed), so
their 16 gold spans were never masked and are not counted above.

```bash
.venv/bin/python scripts/evaluate_precision.py --out results/precision-2026-11-10
```

## 8. Interpretation and limits of these numbers

- **The templates are easy.** The 96 memos come from 8 templates. The held-out run uses new values but the **same templates**, so it shows no over-fitting to specific names or amounts, not robustness to new document types. The architecture's frozen set (1,000 requests, with two blind reviewers for NFR2) has not been built.
- **Recall is measured on the payload,** so it counts what actually left. A gold span missed by the detectors is still counted as caught if another span happened to cover it. Precision is measured on the same templated memos (96.1%, §7b) and as the Open false-trigger rate of the level set (§7); real documents with more headings and boilerplate would likely be over-masked more.
- **The fixes were found on the run-2 dataset.** Run 2 is therefore not an independent measurement; the held-out run is the fairer one. Both fixes are general rules (Arabic determiners; masking all occurrences), not value lists.
- **"Answer correct"** checks that every expected string appears after restoration (the EXP-1 metric). It does not judge fluency or reasoning quality.
  - One observed fluency defect: in the Arabic smoke test the masked apposition "[PERSON_1]، مدير المشتريات" came back as "خالد الشامسي ومدير المشتريات" ("… *and* the procurement director"), which reads as two people.
  - The architecture's optional local rewrite pass for Arabic agreement around restored names (§D step 8) is not built.
  - The same happens in English: in the final container smoke test, "[PERSON_1], Director of Procurement" came back as "Aisha Al Suwaidi and Director of Procurement". The values are right; the model's grammar around a token is not always.
- **Latency is for a 2,000-character single turn** from a laptop to Core42 and Foundry over the internet. Multi-turn Hermes sessions with long histories will be slower, because detection runs on the whole history (cached per message).
- **The load test ran on one laptop.** The gateway, GLiNER (CPU) and the load generator shared one machine, and both model lanes were reached over the internet.
  - The test's conversations reuse the 96 synthetic memos.
  - Its numbers bound what one CPU process sustains. They are not the architecture's two-host pilot.
- **Cost covers the cloud lane only.** Core42 calls are not priced (stand-in for owned hardware).
- **The level set is small and author-labelled** (48 requests, §7). It shows the direction of errors, not a population rate; Core42's content filter, which refused three Secret requests, is a property of the stand-in.
- **The final build's numbers come from one run each.** Earlier runs of the same scripts on earlier builds are kept below each table, so the variation between runs is visible.
- **Run-to-run variance:** run 1 and run 2 differ by less than 1 s in p95 latency. Classifier levels varied for a few items (Confidential vs Sensitive) at temperature 0, which is expected from a hosted model.

